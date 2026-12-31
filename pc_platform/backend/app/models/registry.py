"""Model registry of the platform: every trained weights file, what it was trained on, and where it is used.

Reads what training already leaves behind (outputs/<name>/fit/args.yaml,
results.csv, the dataset's data.yaml and manifest.json); nothing is copied.
Putting a model to use is a change of the station binding's model slot,
made in the binding draft and published like any other change, so the
acceptance records of checks using that slot stop applying (their
fingerprint holds the model's sha256).

The trial run (one frame, one or two models) and reading class names from
weights need cv2 and ultralytics; they are imported only there.
"""
import base64
import csv
import datetime
import json
import re
import threading
import time
from pathlib import Path

import app.configs as sop_configs
import app.video.video_registry as video_registry
from app.project_config import ROOT

TASK_KIND = {'detect': 'detector', 'pose': 'keypoints'}
TRIAL_WIDTH = 1280
_sha_cache = {}


def _rel(path, root=ROOT):
    path, root = Path(path).resolve(), Path(root).resolve()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def file_sha256(path):
    """sha256 of a weights file, remembered while its size and modification time stay the same."""
    stat = Path(path).stat()
    key = (str(Path(path).resolve()), stat.st_size, stat.st_mtime_ns)
    if key not in _sha_cache:
        _sha_cache[key] = video_registry.file_sha256(path)
    return _sha_cache[key]


def _yaml(path):
    import yaml
    try:
        return yaml.safe_load(Path(path).read_text(encoding='utf-8')) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _local(path, root):
    """A path written by training (often absolute) as an existing file, or None."""
    if not path:
        return None
    path = Path(str(path))
    for candidate in (path, Path(root) / path):
        if candidate.exists():
            return candidate
    return None


def names_list(names):
    """data.yaml / model names, either {0: a, 1: b} or [a, b], as a list in class order."""
    if isinstance(names, dict):
        return [names[k] for k in sorted(names, key=int)]
    return list(names or [])


def metrics(results_csv):
    """Last and best epoch of an Ultralytics results.csv: {'epochs', 'last': {metric: value}, 'best': {...}}."""
    try:
        with Path(results_csv).open(encoding='utf-8', newline='') as handle:
            rows = [{k.strip(): v.strip() for k, v in row.items() if k} for row in csv.DictReader(handle)]
    except OSError:
        return None
    if not rows:
        return None

    def numbers(row):
        return {k.removeprefix('metrics/'): round(float(v), 4) for k, v in row.items()
                if k.startswith('metrics/') and v not in ('', 'nan')}

    # Pose runs report box (B) and pose (P) metrics; the pose mAP is what the keypoints are judged by.
    key = next((k for k in ('mAP50-95(P)', 'mAP50-95(B)') if k in numbers(rows[-1])), None)
    best = max(rows, key=lambda r: numbers(r).get(key, -1)) if key else rows[-1]
    return {'epochs': len(rows), 'key': key, 'last': numbers(rows[-1]),
            'best': {'epoch': int(float(best['epoch'])), **numbers(best)}}


def validation_note(data_yaml, manifest):
    """What the dataset's validation numbers can mean."""
    if (data_yaml or {}).get('val') == (data_yaml or {}).get('train'):
        return 'replay', '验证集就是训练集，指标只是训练回看'
    note = (manifest or {}).get('role_note')
    return 'holdout', note or '验证集取自同一批录像的另一时间段，不是独立验证'


def training_info(weights, root=ROOT):
    """What training left next to weights at <run>/fit/weights/<file>.pt; {} when it left nothing.

    Uploaded weights (models/upload.py) have no training records; their upload.json carries the
    task, class names and operator, so they scan like training outputs without a dataset.
    """
    weights = Path(root) / weights
    fit = weights.parents[1] if weights.parent.name == 'weights' else None
    if fit is None:
        return {}
    upload = fit / 'upload.json'
    if upload.exists():
        try:
            meta = json.loads(upload.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            meta = {}
        return {'task': meta.get('task'), 'uploaded': True, 'trainedAt': meta.get('uploadedAt'),
                'classes': meta.get('names') or [], 'imgsz': None, 'by': meta.get('by'),
                'source': meta.get('source'), 'note': meta.get('note')}
    if not (fit / 'args.yaml').exists():
        # 外部训练或合并的模型常把 args.yaml/results.csv 放在 <run>/（fit 的上一级），
        # 权重再拷进 fit/weights/；两种布局都认，否则会显示成“类型未知”而无法放进绑定。
        if not (fit.parent / 'args.yaml').exists():
            return {}
        fit = fit.parent
    args = _yaml(fit / 'args.yaml')
    info = {'task': args.get('task'), 'epochs': args.get('epochs'), 'imgsz': args.get('imgsz'),
            'trainedAt': datetime.datetime.fromtimestamp((fit / 'args.yaml').stat().st_mtime).isoformat(timespec='minutes'),
            'metrics': metrics(fit / 'results.csv')}
    data_path = _local(args.get('data'), root)
    if data_path is not None:
        data = _yaml(data_path)
        manifest_path = data_path.parent / 'manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else {}
        role, note = validation_note(data, manifest)
        info.update(dataset=_rel(data_path, root), classes=names_list(data.get('names')),
                    keypoints=data.get('kpt_shape'), validation=role, validationNote=note)
    elif args.get('data'):
        info.update(dataset=str(args['data']), datasetMissing=True)
    return info


def model_name(weights):
    """models/<名称>/fit/weights/last.pt → <名称>；手动拷贝进来的文件用文件名去扩展名。"""
    parts = Path(weights).parts
    if len(parts) >= 4 and parts[-3:-1] == ('fit', 'weights'):
        return f'任务 {parts[-4]}' if len(parts) >= 5 and parts[-5] == 'jobs' else parts[-4]
    return Path(weights).stem


def _bindings(configs):
    """Every published binding version, newest version of each id marked latest."""
    out = []
    for folder in sorted((Path(configs) / 'bindings').glob('*')):
        versions = sorted(folder.glob('v*.json'), key=lambda p: int(p.stem[1:]))
        for path in versions:
            binding = json.loads(path.read_text(encoding='utf-8'))
            out.append((binding, path == versions[-1]))
    return out


def _library_groups(root):
    """PC 模型库 models/ 下的权重文件：按目录与文件名配对 pt/onnx，含手动拷贝进来的文件。"""
    base = Path(root) / 'models'
    groups = {}
    if not base.is_dir():
        return groups
    for path in sorted(base.rglob('*')):
        if not path.is_file() or path.suffix.lower() not in ('.pt', '.onnx'):
            continue
        if any(part.startswith('.') for part in path.relative_to(base).parts):
            continue        # 跳过 .incoming 等临时目录
        groups.setdefault((path.parent, path.stem), {})[path.suffix.lower()] = path
    return groups


def scan(configs=sop_configs.CONFIG_ROOT, root=ROOT):
    """模型库里的模型：只扫 models/ 目录（PC 模型库），含手动拷贝进来的 .pt / .onnx。"""
    root = Path(root)
    paths, slots = {}, []
    for binding, latest in _bindings(configs):
        for slot, spec in (binding.get('models') or {}).items():
            if spec.get('weights'):
                paths.setdefault(spec['weights'], spec.get('kind'))
                slots.append({'binding': binding['id'], 'version': binding['version'], 'slot': slot, 'latest': latest,
                              'weights': spec['weights'], 'sha256': spec.get('sha256')})
    models, seen = [], set()
    for (folder, _stem), files in sorted(_library_groups(root).items(), key=lambda item: str(item[0])):
        pt, onnx = files.get('.pt'), files.get('.onnx')
        main = pt or onnx
        if main is None:
            continue
        rel_pt = _rel(pt, root) if pt is not None else ''
        rel_onnx = _rel(onnx, root) if onnx is not None else ''
        weights = rel_pt or rel_onnx
        if weights in seen:
            continue
        seen.add(weights)
        if rel_onnx:
            seen.add(rel_onnx)
        entry = {'path': weights, 'name': model_name(weights), 'exists': pt is not None,
                 'files': {'pt': pt is not None, 'onnx': onnx is not None}, 'onnxPath': rel_onnx}
        if pt is not None:
            stat = pt.stat()
            entry.update(sizeBytes=stat.st_size, sha256=file_sha256(pt),
                         modified=datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec='minutes'))
        if onnx is not None:
            entry['onnxSha256'] = file_sha256(onnx)
            if pt is None:
                stat = onnx.stat()
                entry.update(sizeBytes=stat.st_size, sha256=entry['onnxSha256'],
                             modified=datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec='minutes'))
        info = training_info(weights, root) if pt is not None else {}
        entry['kind'] = TASK_KIND.get(info.get('task')) or paths.get(weights)
        entry['training'] = info
        parts = Path(weights).parts
        if len(parts) >= 5 and parts[1] == 'jobs':
            entry['job'] = parts[2]
        entry['usedBy'] = [{k: s[k] for k in ('binding', 'version', 'slot', 'latest')} for s in slots
                           if s['weights'] == weights or (entry.get('sha256') and s['sha256'] == entry['sha256'])]
        models.append(entry)
    # 绑定里登记了但 PC 模型库里找不到文件的权重，也要列出来（显示“文件不存在”）。
    for weights, slot_kind in paths.items():
        if weights in seen or not weights.startswith('models/') or (root / weights).exists():
            continue
        entry = {'path': weights, 'name': model_name(weights), 'exists': False,
                 'files': {'pt': False, 'onnx': False}, 'onnxPath': '',
                 'kind': slot_kind, 'training': {}}
        entry['usedBy'] = [{k: s[k] for k in ('binding', 'version', 'slot', 'latest')} for s in slots
                           if s['weights'] == weights]
        models.append(entry)
    # In use first (in binding order), then the rest newest first.
    order = [s['weights'] for s in slots if s['latest']]
    in_use = sorted((m for m in models if any(u['latest'] for u in m['usedBy'])),
                    key=lambda m: order.index(m['path']) if m['path'] in order else len(order))
    rest = sorted((m for m in models if m not in in_use), key=lambda m: m['training'].get('trainedAt') or m.get('modified') or '',
                  reverse=True)
    return in_use + rest


# ── putting a model on an object ───────────────────────────────────────────────

SLOT_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,31}')
KIND_NAMES = {'detector': '框检测', 'keypoints': '关键点'}


def slot_name(model, taken):
    """按模型名生成一个没被占用的模型位置名：字母开头，只留字母、数字、下划线、连字符。"""
    base = re.sub(r'[^A-Za-z0-9_-]+', '_', str(model.get('name') or 'model')).strip('_-')[:24]
    base = base if re.match(r'[a-z]', base) else f'model_{base or "new"}'
    base = base[:32]
    if base not in taken:
        return base
    for n in range(2, 100):
        candidate = f'{base[:29]}_{n}'
        if candidate not in taken:
            return candidate
    raise ValueError('模型位置名都用完了，请先在工位绑定里清理旧的模型位置')


def object_slot(binding, model, names, slot=None, by=''):
    """对象选用一个模型时在工位绑定里给它一个模型位置：同指纹已有位置就复用，否则新建。

    参数：binding 工位绑定；model 扫描条目（/api/models 的一项）；names 权重里的类别名；
    slot 指定位置名（空则按模型名生成）；by 操作人。
    返回：(slot, spec, warnings)；spec 写进 binding['models']，对象再把 model 指向它。
    异常：权重不存在、类型不是框检测/关键点、或位置名不合规时抛 ValueError。
    新位置不要求先登记训练录像：权重来自模型库，用不用它由对象与工位的选择决定。
    """
    if not model.get('exists'):
        if (model.get('files') or {}).get('onnx'):
            raise ValueError(f'这个模型只有 ONNX，缺少 .pt 权重：{model.get("path")}')
        raise ValueError(f'权重文件不存在：{model.get("path")}')
    kind = model.get('kind')
    if kind not in TASK_KIND.values():
        raise ValueError('只有框检测或关键点模型可以用在对象上')
    models = binding.get('models') or {}
    for name, spec in models.items():
        if spec.get('kind') == kind and (spec.get('sha256') == model.get('sha256')
                                         or spec.get('weights') == model.get('path')):
            return name, spec, [f'沿用已有的模型位置 {name}（同一份权重）']
    name = str(slot or slot_name(model, models)).strip()
    if not SLOT_NAME.fullmatch(name):
        raise ValueError('模型位置名须以字母开头，只含字母、数字、下划线或连字符，最长 32 个字符')
    if name in models:
        raise ValueError(f'工位绑定已经有模型位置 {name}')
    info = model.get('training') or {}
    predict = ({'imgsz': info.get('imgsz') or 640, 'conf': 0.25, 'iou': 0.5, 'maxDet': 50}
               if kind == 'detector' else {'conf': 0.25})
    spec = {'kind': kind, 'weights': model['path'], 'sha256': model.get('sha256'),
            'factsFile': f'{name}.jsonl', 'note': f'模型库：{model.get("name") or model["path"]}',
            'predict': predict, 'trainedOnVideos': [],
            'registered': {'from': model['path'], 'added': True, 'by': str(by).strip(),
                           'at': datetime.datetime.now().isoformat(timespec='seconds')}}
    warnings = []
    if kind == 'detector' and names:
        warnings.append(f'这个模型有 {len(names)} 个类别，选好模型后在“检测类别”里点选属于该对象的类别')
    if info.get('validation') == 'replay':
        warnings.append('这个模型的验证集就是训练集，训练指标不代表准确率，请先用试跑或回放核对')
    return name, spec, warnings


# ── trial run: one frame through one or two models (cv2 + ultralytics) ────────
class Models:
    """Loaded YOLO models by sha256, the few most recently used."""

    def __init__(self, keep=3, loader=None):
        self.keep, self.loader, self.cache, self.lock = keep, loader, {}, threading.Lock()
        self.cold = set()   # loaded but not yet run once: the first predict includes warm-up

    def get(self, path, sha):
        with self.lock:
            if sha not in self.cache:
                if self.loader is None:
                    from ultralytics import YOLO
                    self.loader = lambda p: YOLO(str(p))
                self.cache[sha] = self.loader(path)
                self.cold.add(sha)
                while len(self.cache) > self.keep:
                    self.cache.pop(next(iter(self.cache)))
            model = self.cache.pop(sha)
            self.cache[sha] = model
            return model

    def names(self, path, sha):
        return names_list(self.get(path, sha).names)


def read_frame(video, t=None):
    """(frame, t, duration): the first frame at or after t seconds (the middle when None).

    Read in order from the start: seeking in the HEVC recordings lands on the
    wrong frame or fails, while decoding forward runs at thousands of frames a second.
    """
    import cv2
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开录像：{video}')
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        duration = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        t = duration / 2 if t is None else min(max(float(t), 0.0), max(duration - 1 / fps, 0.0))
        while cap.grab():
            at = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if at + 1e-6 >= t:
                ok, frame = cap.retrieve()
                if not ok:
                    break
                return frame, round(at, 2), round(duration, 2)
        raise ValueError(f'读不到 {t:.1f} 秒处的画面')
    finally:
        cap.release()


def detections(result):
    """Boxes (and keypoints) of one Ultralytics result, in 0–1 image coordinates."""
    names = names_list(result.names)
    out = []
    boxes = result.boxes
    if boxes is None:
        return out
    points = result.keypoints
    for k in range(len(boxes)):
        cls = int(boxes.cls[k])
        item = {'cls': cls, 'name': names[cls] if cls < len(names) else str(cls), 'conf': round(float(boxes.conf[k]), 3),
                'box': [round(float(v), 4) for v in boxes.xyxyn[k]]}
        if points is not None and points.xyn is not None and len(points.xyn) > k:
            conf = points.conf[k] if points.conf is not None else None
            item['points'] = [[round(float(x), 4), round(float(y), 4), round(float(conf[j]), 3) if conf is not None else None]
                              for j, (x, y) in enumerate(points.xyn[k])]
        out.append(item)
    return sorted(out, key=lambda d: -d['conf'])


def trial(models, entries, video, t=None, conf=0.25, root=ROOT):
    """Run each scan entry's model on the frame at t; the frame comes back as a JPEG data URL."""
    import cv2
    frame, at, duration = read_frame(video, t)
    results = []
    for entry in entries:
        model = models.get(Path(root) / entry['path'], entry['sha256'])
        imgsz = (entry.get('training') or {}).get('imgsz') or 640
        if entry['sha256'] in models.cold:
            model.predict(frame, device='cpu', imgsz=imgsz, conf=conf, verbose=False)
            models.cold.discard(entry['sha256'])
        start = time.perf_counter()
        result = model.predict(frame, device='cpu', imgsz=imgsz, conf=conf, verbose=False)[0]
        results.append({'path': entry['path'], 'name': entry['name'], 'imgsz': imgsz,
                        'ms': round((time.perf_counter() - start) * 1000, 1), 'detections': detections(result)})
    height, width = frame.shape[:2]
    if width > TRIAL_WIDTH:
        frame = cv2.resize(frame, (TRIAL_WIDTH, round(height * TRIAL_WIDTH / width)), interpolation=cv2.INTER_AREA)
    ok, jpeg = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise ValueError('画面编码失败')
    return {'t': at, 'duration': duration, 'width': frame.shape[1], 'height': frame.shape[0],
            'frame': 'data:image/jpeg;base64,' + base64.b64encode(jpeg.tobytes()).decode('ascii'), 'results': results}
