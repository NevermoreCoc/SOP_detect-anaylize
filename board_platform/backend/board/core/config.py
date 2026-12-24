"""已发布的工艺与工位绑定：只读，版本文件只增不改。

Layout: config/recipes/<id>/v<n>.json and config/bindings/<id>/v<n>.json。
看板只读取这些版本用于校验工位配置，不发布、不修改。
"""
import json
import re
from pathlib import Path

from board.core.paths import ROOT

CONFIG_ROOT = ROOT / 'config'
KINDS = ('recipes', 'bindings')
VERSION = re.compile(r'v(\d+)\.json')
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')


def _folder(kind, config_id, root=CONFIG_ROOT):
    if kind not in KINDS or not SAFE_ID.fullmatch(config_id or ''):
        raise ValueError('无效的配置类型或标识')
    return Path(root) / kind / config_id


def versions(kind, config_id, root=CONFIG_ROOT):
    folder = _folder(kind, config_id, root)
    found = [int(m.group(1)) for p in folder.glob('v*.json') if (m := VERSION.fullmatch(p.name))]
    return sorted(found)


def ids(kind, root=CONFIG_ROOT):
    """有已发布版本的配置标识。"""
    if kind not in KINDS:
        raise ValueError('无效的配置类型或标识')
    base = Path(root) / kind
    return sorted(p.name for p in base.glob('*') if SAFE_ID.fullmatch(p.name) and versions(kind, p.name, root))


def path_of(kind, config_id, version, root=CONFIG_ROOT):
    return _folder(kind, config_id, root) / f'v{int(version)}.json'


def load(kind, config_id, version=None, root=CONFIG_ROOT):
    """A published version (the latest when version is None)."""
    known = versions(kind, config_id, root)
    if not known:
        raise ValueError(f'没有已发布的{"工艺" if kind == "recipes" else "工位绑定"} {config_id}')
    version = known[-1] if version is None else int(version)
    if version not in known:
        raise ValueError(f'{config_id} 没有版本 v{version}')
    data = json.loads(path_of(kind, config_id, version, root).read_text(encoding='utf-8'))
    if data.get('id') != config_id or data.get('version') != version:
        raise ValueError(f'{config_id} v{version} 的文件内容与其位置不一致')
    return data
