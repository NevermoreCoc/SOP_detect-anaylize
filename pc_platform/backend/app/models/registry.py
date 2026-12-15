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
    """What training left next to weights at <run>/fit/weights/<file>.pt; {} when it left nothing."""
    weights = Path(root) / weights
    fit = weights.parents[1] if weights.parent.name == 'weights' else None
    if fit is None or not (fit / 'args.yaml').exists():
        return {}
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
    """outputs/<name>/fit/weights/last.pt → <name>; outputs/jobs/<id>/… → 任务 <id>."""
    parts = Path(weights).parts
    if len(parts) >= 4 and parts[-3:-1] == ('fit', 'weights'):
        return f'任务 {parts[-4]}' if len(parts) >= 5 and parts[-5] == 'jobs' else parts[-4]
    return Path(weights).name


def _bindings(configs):
    """Every published binding version, newest version of each id marked latest."""
    out = []
    for folder in sorted((Path(configs) / 'bindings').glob('*')):
        versions = sorted(folder.glob('v*.json'), key=lambda p: int(p.stem[1:]))
        for path in versions:
            binding = json.loads(path.read_text(encoding='utf-8'))
            out.append((binding, path == versions[-1]))
    return out


def scan(configs=sop_configs.CONFIG_ROOT, root=ROOT):
    """All model weights: those the published bindings name, and every training output."""
    root = Path(root)
    paths, slots = {}, []
    for binding, latest in _bindings(configs):
        for slot, spec in (binding.get('models') or {}).items():
            if spec.get('weights'):
                paths.setdefault(spec['weights'], spec.get('kind'))
                slots.append({'binding': binding['id'], 'version': binding['version'], 'slot': slot, 'latest': latest,
                              'weights': spec['weights'], 'sha256': spec.get('sha256')})
    for path in sorted(root.glob('outputs/*/fit/weights/last.pt')) + sorted(root.glob('outputs/jobs/*/fit/weights/last.pt')):
        paths.setdefault(_rel(path, root), None)
    models = []
    for weights, slot_kind in paths.items():
        file = root / weights
        entry = {'path': weights, 'name': model_name(weights), 'exists': file.exists()}
        if file.exists():
            stat = file.stat()
            entry.update(sizeBytes=stat.st_size, sha256=file_sha256(file),
                         modified=datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec='minutes'))
        info = training_info(weights, root)
        entry['kind'] = TASK_KIND.get(info.get('task')) or slot_kind
        entry['training'] = info
        parts = Path(weights).parts
        if len(parts) >= 5 and parts[1] == 'jobs':
            entry['job'] = parts[2]
        entry['usedBy'] = [{k: s[k] for k in ('binding', 'version', 'slot', 'latest')} for s in slots
                           if s['weights'] == weights or (entry.get('sha256') and s['sha256'] == entry['sha256'])]
        models.append(entry)
    # In use first (in binding order), then the rest newest first.
    order = [s['weights'] for s in slots if s['latest']]
    in_use = sorted((m for m in models if any(u['latest'] for u in m['usedBy'])),
                    key=lambda m: order.index(m['path']) if m['path'] in order else len(order))
    rest = sorted((m for m in models if m not in in_use), key=lambda m: m['training'].get('trainedAt') or m.get('modified') or '',
                  reverse=True)
    return in_use + rest


# ── putting a model to use ─────────────────────────────────────────────────────

def required_classes(binding, slot):
    """Class names the binding's objects take from a detector slot."""
    return sorted({c for obj in (binding.get('objects') or {}).values() if obj.get('model') == slot
                   for c in obj.get('classes', [])})


def registration(binding, slot, model, names, old_names=None, trained_on=(), known_videos=(), by=''):
    """The binding's model slot with `model` (a scan entry) in it, or ValueError naming what does not fit.

    names: class names read from the new weights; old_names: from the slot's
    current weights (keypoint models must keep the same classes in the same order).
    known_videos: registered fingerprints, or {fingerprint: purpose}; a test recording cannot be a training source.
    Returns (spec, warnings).
    """
    old = (binding.get('models') or {}).get(slot)
    if old is None:
        raise ValueError(f'工位绑定 {binding.get("id")} 没有模型位置 {slot}')
    if old.get('kind') not in TASK_KIND.values():
        raise ValueError(f'{slot} 不是用权重文件的模型，不能替换')
    if not model.get('exists'):
        raise ValueError(f'权重文件不存在：{model["path"]}')
    if model.get('kind') != old['kind']:
        kinds = {'detector': '框检测', 'keypoints': '关键点'}
        raise ValueError(f'{slot} 需要{kinds[old["kind"]]}模型，所选的是{kinds.get(model.get("kind"), "未知类型")}模型')
    if model.get('sha256') == old.get('sha256'):
        raise ValueError(f'{slot} 现在用的就是这个模型')
    if old['kind'] == 'detector':
        missing = [c for c in required_classes(binding, slot) if c not in names]
        if missing:
            raise ValueError(f'新模型没有工位绑定在用的类别：{"、".join(missing)}')
    elif old_names is not None and list(names) != list(old_names):
        raise ValueError(f'关键点模型的类别须与现在的一致（{"、".join(old_names)}），所选的是 {"、".join(names)}')
    trained_on = list(dict.fromkeys(trained_on))
    if not trained_on:
        raise ValueError('请选择训练画面来自哪些录像（这些录像以后只能做训练回看，不能当验收）')
    purposes = known_videos if isinstance(known_videos, dict) else dict.fromkeys(known_videos)
    unknown = [v for v in trained_on if v not in purposes]
    if unknown:
        raise ValueError('训练录像须是已登记的录像')
    if any(purposes[v] == 'test' for v in trained_on):
        raise ValueError('测试录像不能作为训练来源；若确实用它训练过，请先把它的用途改为训练')
    info = model.get('training') or {}
    spec = {**old, 'weights': model['path'], 'sha256': model['sha256'], 'trainedOnVideos': trained_on,
            'trainedOnNote': f'{info.get("dataset") or "数据集未知"}' + (f'（{info["validationNote"]}）' if info.get('validationNote') else ''),
            'registered': {'from': model['path'], 'replaced': old.get('weights'), 'by': str(by).strip(),
                           'at': datetime.datetime.now().isoformat(timespec='seconds')}}
    warnings = ['用到这个模型的检查项，验收记录将不再适用，需用新录像重新验收后才能恢复为已验收']
    imgsz = (old.get('predict') or {}).get('imgsz')
    if info.get('imgsz') and imgsz and info['imgsz'] != imgsz:
        warnings.append(f'模型按输入尺寸 {info["imgsz"]} 训练，运行时设置为 {imgsz}，两者不同可能影响效果')
    if info.get('validation') == 'replay':
        warnings.append('这个模型的验证集就是训练集，训练指标不代表准确率，请先用试跑或回放核对')
    if old['kind'] == 'detector':
        extra = [c for c in names if c not in required_classes(binding, slot)]
        if extra:
            warnings.append(f'新模型还有 {len(extra)} 个类别未被任何对象使用，可在“对象与工位”里映射')
    return spec, warnings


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
