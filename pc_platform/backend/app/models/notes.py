"""模型介绍：用户为每个模型写的一句话说明，按指纹保存，模型页可直接编辑。

职责与位置：模型页展示的“简介”就来自这里；上传、训练产物的自动信息不写在这里。
记录存在 `platform_data/model_notes.json`，只影响页面展示，不参与下发、绑定或识别。
边界：只读写介绍文字；不改权重、不改工位绑定、不判断模型好坏。
"""
import datetime
import json
import threading
from pathlib import Path

FILE = 'model_notes.json'
LOCK = threading.RLock()
MAX_CHARS = 200


def path_of(root):
    return Path(root) / FILE


def load(root):
    """全部模型的介绍：{sha256: {sha256, note, by, at, path}}；文件不存在或损坏时返回空表。"""
    path = path_of(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(root, data):
    path = path_of(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def save(root, sha, note, by='', path=''):
    """写一个模型的介绍（空字符串表示清除）；返回这条记录。"""
    sha = str(sha or '').strip().lower()
    if len(sha) != 64:
        raise ValueError('需要模型的 sha256 才能保存介绍')
    note = str(note or '').strip()
    if len(note) > MAX_CHARS:
        raise ValueError(f'模型介绍最多 {MAX_CHARS} 个字')
    with LOCK:
        data = load(root)
        if note:
            data[sha] = {'sha256': sha, 'note': note, 'by': str(by or '').strip(),
                         'at': datetime.datetime.now().isoformat(timespec='seconds'), 'path': str(path or '')}
        else:
            data.pop(sha, None)
        _write(root, data)
        return data.get(sha) or {}


def annotate(models, root):
    """给 /api/models 的扫描结果补上用户写的介绍：note / noteBy / noteAt。"""
    notes = load(root)
    for model in models:
        entry = notes.get(model.get('sha256') or '') or {}
        model['note'] = entry.get('note') or ''
        model['noteBy'] = entry.get('by') or ''
        model['noteAt'] = entry.get('at') or ''
    return models


def forget(root, sha):
    """删掉一个模型的介绍；模型权重已被删除时调用。"""
    with LOCK:
        data = load(root)
        if data.pop(str(sha or '').strip().lower(), None) is not None:
            _write(root, data)
