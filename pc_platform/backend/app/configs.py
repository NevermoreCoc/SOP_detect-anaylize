"""Published recipes and station bindings, stored as immutable versions.

Layout: app/recipes/<id>/v<n>.json and app/bindings/<id>/v<n>.json.
A published version is never edited; a change is a new version. Runs keep a
full snapshot of the versions they used.
"""
import json
import math
import re
from pathlib import Path

from app.paths import ROOT

CONFIG_ROOT = ROOT / 'app'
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

# ── the action library (atoms): shared by every recipe, grows by appending ──────────

LIBRARY_PATH = ROOT / 'config/atoms/library.v1.json'
MODES = ('coverage', 'count')


def library_path(root=CONFIG_ROOT):
    """The library beside a config root (a sandbox copy has its own), else the project's."""
    local = Path(root) / 'atoms/library.v1.json'
    return local if local.exists() else LIBRARY_PATH


def load_library(root=CONFIG_ROOT):
    return json.loads(library_path(root).read_text(encoding='utf-8'))


PRIMITIVES_PATH = ROOT / 'config/recognition/primitives.v1.json'


def load_primitives():
    """Recognition parameter metadata for the editor; no recognition code lives on PC."""
    return json.loads(PRIMITIVES_PATH.read_text(encoding='utf-8'))


def _condition_objects(condition):
    """Logical object references in a frame condition, for configuration checks only."""
    if not isinstance(condition, dict) or len(condition) != 1:
        return []
    kind, params = next(iter(condition.items()))
    if not isinstance(params, dict):
        return []
    if kind == 'inRegion':
        return [params.get('subject'), (params.get('region') or {}).get('of')]
    keys = {'held': ('anyOf', 'allOf'), 'notHeld': ('objects',), 'seen': ('objects',),
            'notSeen': ('objects',), 'pickedUp': ('objects',), 'putDown': ('objects',),
            'handMotion': ('near',), 'contact': ('from', 'to')}.get(kind, ())
    return [obj for key in keys for obj in params.get(key, [])]


def recipe_errors(recipe, binding, atoms):
    """Lightweight structure and reference checks for publishing.

    Orin performs the authoritative recognition and judgment validation when it
    receives the configuration. PC deliberately contains no execution engine.
    """
    errors = []
    if recipe.get('schemaVersion') not in ('sop.recipe.v2', 'sop.recipe.v3'):
        errors.append('不支持的工艺格式')
    if binding.get('schemaVersion') not in ('sop.binding.v1', 'sop.binding.v2'):
        errors.append('不支持的工位绑定格式')
    if not recipe.get('id') or type(recipe.get('version')) is not int:
        errors.append('工艺标识或版本缺失')
    if not binding.get('id') or type(binding.get('version')) is not int:
        errors.append('工位绑定标识或版本缺失')
    if binding.get('recipeId') != recipe.get('id'):
        errors.append('工位绑定不属于该工艺')
    if recipe.get('orderMode', 'dependencies') not in ('strict', 'dependencies'):
        errors.append('orderMode 必须为 strict 或 dependencies')
    gap = recipe.get('maxToleratedGapS')
    if gap is not None and (type(gap) not in (int, float) or not math.isfinite(gap) or gap < 0):
        errors.append('最大容忍间隙必须为非负秒数，或留空')
    cards = recipe.get('cards')
    if not isinstance(cards, list) or not cards or any(not isinstance(card, dict) for card in cards):
        return errors + ['至少需要一张有效的工序卡片']
    card_ids = [card.get('id') for card in cards]
    if len(set(card_ids)) != len(card_ids):
        errors.append('卡片标识重复')
    entries = [(card, c) for card in cards for c in card.get('checks', [])]
    if not entries or any(not isinstance(c, dict) for _, c in entries):
        return list(dict.fromkeys(errors + ['每张工序卡片至少需要有效的检查项']))
    roles = binding.get('roles', {})
    for _, c in entries:
        cid = c.get('id')
        if not cid:
            errors.append('检查项标识缺失')
        if c.get('atom') not in atoms:
            errors.append(f'{cid} 引用未知动作')
        if c.get('targets') not in recipe.get('roles', {}):
            errors.append(f'{cid} 的目标角色未在工艺中声明')
        elif not roles.get(c['targets']):
            errors.append(f'{cid} 的目标角色 {c["targets"]} 未在工位绑定中对应物理目标')
        req = c.get('requirement') or {}
        if not c.get('subject') or req.get('type') not in ('coverage', 'count'):
            errors.append(f'{cid} 的对象或完成条件缺失')
        if req.get('type') == 'count' and (type(req.get('count')) is not int or req['count'] < 1):
            errors.append(f'{cid} 的次数必须为正整数')
        standard = c.get('standardS')
        if standard is not None and (type(standard) not in (int, float) or standard <= 0):
            errors.append(f'{cid} 的标准耗时必须是正数（秒），不填则留空')
        for dep in c.get('requires', []):
            if not isinstance(dep, dict) or not isinstance(dep.get('from'), list) or not dep['from'] \
                    or dep.get('scope') not in ('all', 'same_target'):
                errors.append(f'{cid} 的前置条件无效')
        recognition = c.get('recognition') or {}
        for condition in recognition.get('frame', []) if isinstance(recognition.get('frame', []), list) else []:
            for obj in _condition_objects(condition):
                if obj not in recipe.get('objects', {}):
                    errors.append(f'{cid} 引用的对象 {obj} 未在工艺 objects 中声明')
                elif obj not in binding.get('objects', {}):
                    errors.append(f'{cid} 引用的对象 {obj} 未在工位绑定中映射到检测类别')
    for name, spec in binding.get('objects', {}).items():
        if spec.get('model') not in binding.get('models', {}):
            errors.append(f'绑定对象 {name} 引用了未登记的模型 {spec.get("model")}')
    if errors:
        return list(dict.fromkeys(errors))

    ids = [c['id'] for _, c in entries]
    if len(set(ids)) != len(ids):
        errors.append('步骤或原子实例标识重复')
    lookup = {c['id']: c for _, c in entries}
    targets = {c['id']: tuple(roles[c['targets']]) for _, c in entries}
    for values in targets.values():
        if len(set(values)) != len(values):
            errors.append('目标组中的物理目标不能重复')
    for _, c in entries:
        cid = c['id']
        for dep in c.get('requires', []):
            parents = dep['from']
            if any(parent not in lookup for parent in parents):
                errors.append(f'{cid} 的前置实例不存在')
                continue
            if dep['scope'] != 'same_target':
                continue
            if not targets[cid]:
                errors.append(f'{cid} 没有目标，不能使用对应位置前置')
            for target in targets[cid]:
                owners = [p for p in parents if lookup[p]['requirement']['type'] == 'coverage'
                          and target in targets[p]]
                if len(owners) != 1:
                    errors.append(f'{cid} 的目标 {target} 必须唯一对应一个前置实例的必做目标')
            for parent in parents:
                if lookup[parent]['requirement']['type'] != 'coverage' \
                        or not set(targets[parent]) & set(targets[cid]):
                    errors.append(f'{cid} 的对应位置前置 {parent} 不覆盖本实例的任何目标，前置会被忽略；请改用全部完成在前')
    groups = {}
    for _, c in entries:
        groups.setdefault((c['atom'], c['subject']), []).append(c)
    for (action, subject), members in groups.items():
        seen = set()
        for c in members:
            values = set(targets[c['id']])
            if len(members) > 1 and (not values or seen & values):
                errors.append(f'动作 {action}／对象 {subject} 对应多个实例且目标重叠，无法确定证据归属；请区分对象或目标')
                break
            seen |= values
    visiting, done = set(), set()

    def visit(cid):
        if cid in visiting:
            errors.append('前置条件存在环路')
            return
        if cid in done:
            return
        visiting.add(cid)
        for dep in lookup[cid].get('requires', []):
            for parent in dep['from']:
                if parent in lookup:
                    visit(parent)
        visiting.discard(cid)
        done.add(cid)

    for cid in ids:
        visit(cid)
    return list(dict.fromkeys(errors))


def add_atom(name, description, unit, mode, subject, by, subject_name=None, root=CONFIG_ROOT):
    """Append an action to the library; existing actions are never changed or removed.

    subject: an existing subject id, or None with subject_name to add a new subject.
    Returns (atom id, atom). The library file is in git: review and commit it.
    """
    import datetime
    name, unit, by = str(name or '').strip(), str(unit or '').strip(), str(by or '').strip()
    if not name or not unit or not by:
        raise ValueError('请填写动作名称、计数单位和添加人')
    if mode not in MODES:
        raise ValueError('完成方式须是“每个位置做一次”或“累计次数”')
    path = library_path(root)
    data = json.loads(path.read_text(encoding='utf-8'))
    if any(a['name'] == name for a in data['atoms'].values()):
        raise ValueError(f'动作库里已有“{name}”')
    if subject is None:
        subject_name = str(subject_name or '').strip()
        if not subject_name:
            raise ValueError('请选择或填写操作对象')
        if subject_name in data['subjects'].values():
            raise ValueError(f'操作对象“{subject_name}”已存在，请直接选择')
        subject = next(f'custom_{n}' for n in range(1, 10000) if f'custom_{n}' not in data['subjects'])
        data['subjects'][subject] = subject_name
    elif subject not in data['subjects']:
        raise ValueError('操作对象不在动作库中')
    atom_id = next(f'custom.a{n}' for n in range(1, 10000) if f'custom.a{n}' not in data['atoms'])
    atom = {'name': name, 'description': str(description or '').strip() or name, 'defaultSubject': subject,
            'defaultMode': mode, 'unit': unit,
            'added': {'by': by, 'at': datetime.datetime.now().isoformat(timespec='seconds')}}
    data['atoms'][atom_id] = atom
    data['version'] = data.get('version', 1) + 1
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    tmp.replace(path)
    return atom_id, atom
