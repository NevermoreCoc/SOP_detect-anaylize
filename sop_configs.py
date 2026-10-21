"""Published recipes and station bindings, stored as immutable versions.

Layout: prototype_sop/recipes/<id>/v<n>.json and prototype_sop/bindings/<id>/v<n>.json.
A published version is never edited; a change is a new version. Runs keep a
full snapshot of the versions they used.
"""
import json
import re
from pathlib import Path

from project_config import ROOT

CONFIG_ROOT = ROOT / 'prototype_sop'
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


def catalog(root=CONFIG_ROOT):
    """{kind: [{id, versions, title, recipeId}]} of everything published."""
    result = {}
    for kind in KINDS:
        entries = []
        for folder in sorted(p for p in (Path(root) / kind).iterdir() if p.is_dir()):
            known = versions(kind, folder.name, root)
            if not known:
                continue
            latest = load(kind, folder.name, known[-1], root)
            entries.append({'id': folder.name, 'versions': known,
                            'title': latest.get('title') or latest.get('station') or folder.name,
                            'recipeId': latest.get('recipeId')})
        result[kind] = entries
    return result


def layout_path(recipe_id, root=CONFIG_ROOT):
    if not SAFE_ID.fullmatch(recipe_id or ''):
        raise ValueError('无效的工艺标识')
    return Path(root) / 'layouts' / f'{recipe_id}.json'


def load_layout(recipe_id, root=CONFIG_ROOT):
    """Canvas coordinates of a recipe's checks; not versioned with the recipe and never judged."""
    path = layout_path(recipe_id, root)
    if not path.exists():
        return {'schemaVersion': 'sop.layout.v1', 'recipeId': recipe_id, 'nodes': {}}
    return json.loads(path.read_text(encoding='utf-8'))


def save_layout(recipe_id, layout, root=CONFIG_ROOT):
    nodes = layout.get('nodes') if isinstance(layout, dict) else None
    if not isinstance(nodes, dict):
        raise ValueError('布局须包含 nodes')
    clean = {}
    for node_id, point in sorted(nodes.items()):
        if not SAFE_ID.fullmatch(node_id) or not isinstance(point, dict):
            raise ValueError(f'布局节点 {node_id} 无效')
        x, y = point.get('x'), point.get('y')
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e6 for v in (x, y)):
            raise ValueError(f'布局节点 {node_id} 的坐标无效')
        clean[node_id] = {'x': round(float(x), 1), 'y': round(float(y), 1)}
    data = {'schemaVersion': 'sop.layout.v1', 'recipeId': recipe_id,
            'note': '流程画布的节点坐标，只影响显示，不属于工艺版本、不参与判定。', 'nodes': clean}
    path = layout_path(recipe_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return data