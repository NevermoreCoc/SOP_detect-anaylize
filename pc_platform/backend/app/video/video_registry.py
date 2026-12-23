"""Registered recordings: fingerprint, file location and the camera source they come from.

A run may only use a registered recording whose source belongs to the
station binding. Registering never touches the original file.

Each recording has a purpose, after EricPomerantz/SOP `recordings.py`
(`splits.yaml`, commit 3f004fd): training and tuning recordings may feed
models and parameters; test recordings never do, and only they can serve
as acceptance. A recording already in a training lineage cannot become a
test recording.
"""
import datetime
import hashlib
import json
from pathlib import Path

from app.project_config import ROOT

REGISTRY = ROOT / 'data/video_registry.json'
PURPOSES = {'training': '训练', 'tuning': '调参', 'test': '测试'}
VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.mov', '.m4v', '.ts', '.flv', '.webm', '.mpg', '.mpeg', '.wmv')


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def load_registry(path=REGISTRY):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('schemaVersion') != 'sop.video_registry.v1':
        raise ValueError('录像登记表格式不支持')
    return data


def _write(registry, path):
    Path(path).write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def find(sha, path=REGISTRY):
    return next((v for v in load_registry(path)['videos'] if v['sha256'] == sha), None)


def video_file(entry, root=ROOT):
    location = Path(entry['path'])
    return location if location.is_absolute() else Path(root) / location


def purpose_label(entry):
    """The purpose in words; recordings registered before purposes existed say so."""
    if entry is None:
        return '未登记'
    return PURPOSES.get(entry.get('purpose'), '未标用途')


def check_purpose(purpose):
    if purpose not in PURPOSES:
        raise ValueError(f'录像用途须是{"、".join(PURPOSES.values())}之一')


def check_video_file(video):
    """确认这是一段可回放的录像文件；支持 mp4 / mkv / avi / mov 等常见容器。"""
    path = Path(video)
    if not path.is_file():
        raise ValueError(f'找不到录像文件：{path}')
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError(f'不支持的录像格式：{path.suffix or "无扩展名"}（支持 {"、".join(VIDEO_EXTENSIONS)}）')
    if path.stat().st_size <= 0:
        raise ValueError(f'录像文件为空：{path}')
    return path


def ensure(video, source, by='PC', note='', path=REGISTRY, root=ROOT):
    """把本地任意位置的录像登记为工位相机源候选（不要求训练/调参/测试用途）。

    已登记同一指纹时直接复用；原登记文件已不存在时更新为新路径。返回登记条目。
    """
    video = check_video_file(video)
    if not str(source or '').strip():
        raise ValueError('录像来源不能为空')
    registry = load_registry(path)
    sha = file_sha256(video)
    existing = next((v for v in registry['videos'] if v['sha256'] == sha), None)
    if existing is not None:
        old = video_file(existing, root)
        if not old.is_file():
            existing['path'] = _stored_path(video, root)
            _write(registry, path)
        return existing
    entry = {'sha256': sha, 'path': _stored_path(video, root), 'source': str(source).strip(),
             'registeredBy': str(by or 'PC').strip() or 'PC',
             'registeredAt': datetime.date.today().isoformat(), 'note': note}
    registry['videos'].append(entry)
    _write(registry, path)
    return entry


def _stored_path(video, root=ROOT):
    """仓库根内的文件存相对路径，仓库外的本地录像保留绝对路径。"""
    try:
        return video.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return str(video.resolve())


def register(video, source, by, note='', path=REGISTRY, root=ROOT, purpose=None, lineage=()):
    """Add a recording (fingerprinted now) as coming from a camera source; returns the entry.

    lineage: fingerprints known to have fed training or tuning (a test recording must not be one).
    """
    video = Path(video)
    if not video.is_file():
        raise ValueError(f'找不到录像文件：{video}')
    if not by.strip():
        raise ValueError('需要填写登记人')
    check_purpose(purpose)
    registry = load_registry(path)
    sha = file_sha256(video)
    if any(v['sha256'] == sha for v in registry['videos']):
        raise ValueError('该录像已登记')
    if purpose == 'test' and sha in set(lineage):
        raise ValueError('这段录像已用于训练或调参，不能登记为测试录像')
    try:
        stored = video.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        stored = str(video.resolve())
    entry = {'sha256': sha, 'path': stored, 'source': source, 'purpose': purpose, 'registeredBy': by.strip(),
             'registeredAt': datetime.date.today().isoformat(), 'note': note}
    registry['videos'].append(entry)
    _write(registry, path)
    return entry


def set_purpose(sha, purpose, by, lineage=(), path=REGISTRY):
    """Change a recording's purpose; every change is kept in purposeHistory."""
    check_purpose(purpose)
    if not str(by).strip():
        raise ValueError('需要填写修改人')
    registry = load_registry(path)
    entry = next((v for v in registry['videos'] if v['sha256'] == sha), None)
    if entry is None:
        raise ValueError('录像未登记')
    if purpose == 'test' and sha in set(lineage):
        raise ValueError('这段录像已用于训练或调参，不能改为测试录像')
    entry.setdefault('purposeHistory', []).append(
        {'from': entry.get('purpose'), 'to': purpose, 'by': str(by).strip(), 'at': datetime.date.today().isoformat()})
    entry['purpose'] = purpose
    _write(registry, path)
    return entry


def is_acceptance_recording(entry, lineage=()):
    """Only a registered test recording outside every training lineage can serve as acceptance."""
    return bool(entry) and entry.get('purpose') == 'test' and entry['sha256'] not in set(lineage)


def source_for(sha, binding, path=REGISTRY):
    """The binding source a registered recording belongs to; raises when unregistered or foreign."""
    entry = find(sha, path)
    if entry is None:
        raise ValueError('录像未登记，不能用于运行')
    if entry['source'] not in {s['id'] for s in binding.get('sources', [])}:
        raise ValueError(f'录像属于来源 {entry["source"]}，不属于工位绑定 {binding["id"]}')
    return entry['source']


def binding_lineage(bindings):
    """Fingerprints of recordings the bindings' models were trained on."""
    return {v for b in bindings for spec in b.get('models', {}).values() for v in spec.get('trainedOnVideos', [])}


def training_lineage(sha, binding):
    """Models of the binding that were trained on this recording (non-empty means 训练回看)."""
    return sorted(m for m, spec in binding.get('models', {}).items() if sha in spec.get('trainedOnVideos', []))
