"""Registered recordings: fingerprint, file location and the camera source they come from.

A run may only use a registered recording whose source belongs to the
station binding. Registering never touches the original file.

Each recording has a purpose, after EricPomerantz/SOP `recordings.py`
(`splits.yaml`, commit 3f004fd): training and tuning recordings may feed
models and parameters; test recordings never do, and only they can serve
as acceptance. A recording already in a training lineage cannot become a
test recording.
"""
import csv
import datetime
import hashlib
import json
import re
from pathlib import Path

from app.paths import ROOT

REGISTRY = ROOT / 'data/video_registry.json'
PURPOSES = {'training': '训练', 'tuning': '调参', 'test': '测试'}


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


DEFAULT_LINEAGE = ['data/**/annotations.json', 'data/**/manifest.json', 'data/annotation_*.csv',
                   'outputs/*/summary.json', 'outputs/*/reference/action_reference.json']
SHA = re.compile(r'[0-9a-f]{64}')


def lineage_fingerprints(paths):
    """Recording fingerprints referenced by training datasets and annotation records."""
    found, unresolved = {}, set()

    def add_path(value):
        candidate = Path(value)
        if candidate.suffix.lower() in ('.mp4', '.avi', '.mov', '.mkv'):
            if candidate.is_file():
                found.setdefault(file_sha256(candidate), str(value))
            else:
                unresolved.add(str(value))

    def walk(value, key=''):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str):
            lowered = key.lower()
            if 'video' in lowered and 'sha' in lowered and SHA.fullmatch(value):
                found.setdefault(value, value)
            elif 'video' in lowered:
                add_path(value)

    for path in paths:
        path = Path(path)
        if path.suffix == '.csv':
            with path.open(encoding='utf-8-sig', newline='') as handle:
                for row in csv.DictReader(handle):
                    if row.get('source_video'):
                        add_path(row['source_video'])
        else:
            walk(json.loads(path.read_text(encoding='utf-8-sig')))
    return found, sorted(unresolved)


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



def binding_lineage(bindings):
    """Fingerprints of recordings the bindings' models were trained on."""
    return {v for b in bindings for spec in b.get('models', {}).values() for v in spec.get('trainedOnVideos', [])}

