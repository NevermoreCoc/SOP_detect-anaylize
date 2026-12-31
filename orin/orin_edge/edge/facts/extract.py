"""逐采样帧的画面事实：把一个工位绑定里的所有模型都跑在同一帧上。

职责：按采样时刻跑检测模型与关键点模型；MediaPipe 手部要逐帧喂入，跟踪才连续，
所以它每一帧都跑，其余模型只在采样时刻跑。
输入输出：输入是帧、采样时刻与绑定里的模型登记；输出是 {模型名: facts 记录} 的 dict。
边界：只产出事实，不做判定；模型权重必须与绑定登记的指纹一致（或由调用方明确换成已导出的 engine），
模型清单由工位绑定决定，运行时会把 engine 指纹随每一轮一起记录。
"""
from pathlib import Path

from edge.facts.pen import to_record
from edge.facts.postprocess import suppress_pen_fragments
from edge.tools.paths import ROOT
from edge.records.videos import file_sha256

# 后处理步骤名：(函数, 记录被删对象的键名 —— 与其他检测输出同名的键)
POSTPROCESS = {'suppress_pen_fragments': (suppress_pen_fragments, 'removed_pen_fragments')}


def resolve_weights(name, spec, root=ROOT):
    """定位一个模型的 .pt 权重：先看绑定登记路径，找不到或指纹不符时按 sha256 在 models/pt 下找。

    binding 里的 weights 是 PC 发布时的路径，可能与本机目录不同；按 sha256 匹配可以避免
    因路径差异误判。返回权重路径；找不到时抛 ValueError（不拿指纹不符的权重凑数）。
    """
    root = Path(root)
    weights = Path(root) / spec['weights']
    sha = spec.get('sha256')
    if not sha:
        return weights
    if weights.is_file() and file_sha256(weights) == sha:
        return weights
    folder = root / 'models' / 'pt'
    if folder.is_dir():
        for candidate in sorted(folder.rglob('*.pt')):
            if candidate.is_file() and file_sha256(candidate) == sha:
                return candidate
    if weights.is_file():
        raise ValueError(f'模型 {name} 的权重与工位绑定登记的指纹不一致')
    raise ValueError(f'模型 {name} 的权重不存在：{weights}')


def load_models(binding, device='cpu', engines=None, root=ROOT):
    """按绑定里的模型登记加载模型，返回 {模型名: 已加载对象}。

    binding: 工位绑定，`models` 里每项给出 kind（detector／keypoints／hands）、weights 与 sha256。
    device: 推理设备名，原样传给 ultralytics。
    engines: 可选的 {模型名: engine 相对路径}，边端用 TensorRT engine 代替原始权重；
        engine 文件与其指纹由调用方自己记录（它依赖于导出它的设备与 TensorRT 版本）。
    root: 相对路径的基准目录。
    异常：权重文件找不到或指纹与登记不一致时抛 ValueError。
    """
    from ultralytics import YOLO
    engines = engines or {}
    loaded = {}
    for name, spec in binding['models'].items():
        if spec['kind'] == 'hands':
            from edge.facts.mediapipe_hands import HandProcessor
            loaded[name] = HandProcessor()
            continue
        if name in engines:
            loaded[name] = YOLO(str(Path(root) / engines[name]), task='pose' if spec['kind'] == 'keypoints'
                                else 'detect')
            continue
        loaded[name] = YOLO(str(resolve_weights(name, spec, root)))
    return loaded


def resolve_device(device='cpu'):
    """推理设备取值：auto 有 CUDA 就用 cuda:0，否则 cpu；其它值原样返回。

    慢模型下设备决定延迟，所以允许工位运行参数写 auto，按现场机器自动挑；
    探测失败（没装 torch 或 CUDA 不可用）时退回 cpu，不让识别起不来。
    """
    if device != 'auto':
        return device
    try:
        import torch
        return 'cuda:0' if torch.cuda.is_available() else 'cpu'
    except Exception:
        return 'cpu'


def detector_record(model, spec, frame, sample_t, t, device='cpu', imgsz=None):
    """跑一次检测，返回这一帧的事实记录。

    model: 已加载的检测模型；spec: 绑定里的模型登记（`predict` 段给 imgsz／conf／iou／maxDet，
    `postprocess` 段按名字选用 POSTPROCESS 里的后处理）；frame: 输入帧；
    sample_t: 采样时刻（来源时间）；t: 该帧的帧时间；device: 推理设备名；
    imgsz: 可选的统一推理尺寸（工位运行参数里的 predictImgsz），给了就覆盖绑定登记值。
    返回：{'source_time_s', 'frame_time_s', 'predictions': [{'class_id','class_name','confidence','bbox_xyxy'}]}；
    被后处理删掉的预测按步骤键（例如 'removed_pen_fragments'）一并记入，便于追溯。
    """
    p = spec.get('predict', {})
    pred = model.predict(frame, device=device, imgsz=imgsz or p.get('imgsz', 640), conf=p.get('conf', 0.25),
                         iou=p.get('iou', 0.7), max_det=p.get('maxDet', 300), verbose=False)[0]
    predictions = [{'class_id': int(b.cls.item()), 'class_name': pred.names[int(b.cls.item())],
                    'confidence': float(b.conf.item()), 'bbox_xyxy': b.xyxy[0].tolist()} for b in pred.boxes]
    record = {'source_time_s': sample_t, 'frame_time_s': round(t, 6)}
    for step in spec.get('postprocess', []):
        function, key = POSTPROCESS[step]
        predictions, removed = function(predictions)
        record[key] = removed
    record['predictions'] = predictions
    return record


def hands_record(sample_t, results):
    """把 MediaPipe 的手部结果转成记录：每只手给标签、分数与归一化关键点。

    左右标签原样保留供追溯，但不用来做判断（未镜像视频上标签是反的）。
    返回：{'source_time_s', 'hands': [{'mediapipe_label','score','landmarks'}]}，未检测到手时列表为空。
    """
    return {'source_time_s': sample_t, 'hands': [
        {'mediapipe_label': h.classification[0].label, 'score': h.classification[0].score,
         'landmarks': [[p.x, p.y] for p in lm.landmark]}
        for lm, h in zip(results.multi_hand_landmarks or [], results.multi_handedness or [])]}


class FrameFacts:
    """把一个绑定的所有模型跑在同一帧上：实时运行时的逐帧步骤。

    binding: 工位绑定；device: 推理设备名；engines: 见 load_models；
    models: 可选的已加载模型（不给则按绑定自己加载），便于复用或测试替换。
    """

    def __init__(self, binding, device='cpu', engines=None, root=ROOT, models=None, imgsz=None):
        self.binding, self.device = binding, resolve_device(device)
        self.imgsz = imgsz
        self.models = models if models is not None else load_models(binding, self.device, engines, root)
        self.hands_models = [m for m, spec in binding['models'].items() if spec['kind'] == 'hands']

    def track_hands(self, frame):
        """对这一帧跑 MediaPipe 手部（它靠跨帧跟踪，所以每一帧都要喂）。

        返回：{模型名: MediaPipe 结果}。
        """
        return {m: self.models[m].process_frame(frame) for m in self.hands_models}

    def sample(self, frame, sample_t, t, hand_results=None):
        """一个采样时刻的 {模型名: facts 记录}。

        frame: 采样帧；sample_t: 采样时刻；t: 帧时间；hand_results: 已算好的手部结果
        （给了就不重复跑 MediaPipe）。按模型的 kind 分派：检测器、关键点、手部。
        """
        hand_results = self.track_hands(frame) if hand_results is None else hand_results
        records = {}
        for name, spec in self.binding['models'].items():
            if spec['kind'] == 'detector':
                records[name] = detector_record(self.models[name], spec, frame, sample_t, t, self.device, self.imgsz)
            elif spec['kind'] == 'keypoints':
                p = spec.get('predict', {})
                records[name] = to_record(sample_t, self.models[name].predict(
                    frame, device=self.device, imgsz=self.imgsz or 640, conf=p.get('conf', 0.25), verbose=False)[0])
            else:
                records[name] = hands_record(sample_t, hand_results[name])
        return records

    def close(self):
        """释放所有 MediaPipe 手部模型（YOLO 侧不需要显式释放）。"""
        for m in self.hands_models:
            self.models[m].close()
