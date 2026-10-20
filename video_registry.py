"""Registered recordings: fingerprint, file location and the camera source they come from.

A run may only use a registered recording whose source belongs to the
station binding. Registering never touches the original file.
"""
import datetime
import hashlib
import json
from pathlib import Path

from project_config import ROOT

REGISTRY = ROOT / 'data/video_registry.json'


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


def find(sha, path=REGISTRY):
    return next((v for v in load_registry(path)['videos'] if v['sha256'] == sha), None)


def video_file(entry, root=ROOT):
    location = Path(entry['path'])
    return location if location.is_absolute() else Path(root) / location


def register(video, source, by, note='', path=REGISTRY, root=ROOT):
    """Add a recording (fingerprinted now) as coming from a camera source; returns the entry."""
    video = Path(video)
    if not video.is_file():
        raise ValueError(f'找不到录像文件：{video}')
    if not by.strip():
        raise ValueError('需要填写登记人')
    registry = load_registry(path)
    sha = file_sha256(video)
    if any(v['sha256'] == sha for v in registry['videos']):
        raise ValueError('该录像已登记')
    try:
        stored = video.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        stored = str(video.resolve())
    entry = {'sha256': sha, 'path': stored, 'source': source, 'registeredBy': by.strip(),
             'registeredAt': datetime.date.today().isoformat(), 'note': note}
    registry['videos'].append(entry)
    Path(path).write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return entry


def source_for(sha, binding, path=REGISTRY):
    """The binding source a registered recording belongs to; raises when unregistered or foreign."""
    entry = find(sha, path)
    if entry is None:
        raise ValueError('录像未登记，不能用于运行')
    if entry['source'] not in {s['id'] for s in binding.get('sources', [])}:
        raise ValueError(f'录像属于来源 {entry["source"]}，不属于工位绑定 {binding["id"]}')
    return entry['source']


def training_lineage(sha, binding):
    """Models of the binding that were trained on this recording (non-empty means 训练回看)."""
    return sorted(m for m, spec in binding.get('models', {}).items() if sha in spec.get('trainedOnVideos', []))
