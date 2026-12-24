"""工位屏的工步分配：这块屏显示哪些工步、怎么分组、什么顺序、画面放哪。

存 `platform_data/stations/<工位>/layout.json`，只影响看板显示：不改工艺、不下发 Orin，Orin 照常判定
全部工步。没有保存过时按工艺的工序卡片分组。工艺换版后，已不存在的工步自动去掉，新增的工步放进
“其他工步”，不会悄悄漏掉。
"""
import json
from pathlib import Path

from board.storage import read_json, windows_retry

VIDEO_PLACES = ('main', 'side', 'off')      # 画面为主 / 画面在侧边 / 不显示画面
MAX_TITLE = 40


def path_of(station_dir):
    return Path(station_dir) / 'layout.json'


def default(steps):
    """按工序卡片分组：steps 是 stations.recipe_steps() 的结果。"""
    groups = {}
    for step in steps:
        group = groups.setdefault(step['card'], {'id': step['card'], 'title': step['cardTitle'], 'steps': []})
        group['steps'].append(step['check'])
    return {'custom': False, 'video': 'main', 'groups': list(groups.values()), 'hidden': []}


def load(station_dir, steps):
    """当前工艺下可用的分配；文件不存在或损坏时退回默认分组。"""
    path = path_of(station_dir)
    if not path.exists():
        return default(steps)
    try:
        saved = clean(read_json(path))
    except ValueError:      # 读不出（占用等）要报错，不能当成没有保存过
        return default(steps)
    if not steps:       # 工艺读不到时不能把保存过的分配当成“全部失效”
        return {'custom': True, **saved}
    known = [s['check'] for s in steps]
    groups = [{**g, 'steps': [c for c in g['steps'] if c in known]} for g in saved['groups']]
    hidden = [c for c in saved['hidden'] if c in known]
    placed = {c for g in groups for c in g['steps']} | set(hidden)
    fresh = [c for c in known if c not in placed]
    if fresh:
        other = next((g for g in groups if g['id'] == 'other'), None)
        if other is None:
            other = {'id': 'other', 'title': '其他工步', 'steps': []}
            groups.append(other)
        other['steps'] = other['steps'] + fresh
    if not any(g['steps'] for g in groups):
        return default(steps)
    return {'custom': True, 'video': saved['video'], 'groups': groups, 'hidden': hidden}


def clean(data):
    """检查一份分配的结构，只保留认识的字段。"""
    if not isinstance(data, dict) or not isinstance(data.get('groups'), list):
        raise ValueError('工步分配需要 groups 列表')
    video = data.get('video', 'main')
    if video not in VIDEO_PLACES:
        raise ValueError(f'video 只能是 {VIDEO_PLACES} 之一')
    groups, ids, placed = [], set(), set()

    def take(checks):
        if not isinstance(checks, list) or not all(isinstance(c, str) and c for c in checks):
            raise ValueError('工步要写成检查项标识的列表')
        for check in checks:
            if check in placed:
                raise ValueError(f'工步 {check} 重复分配')
            placed.add(check)
        return list(checks)

    for group in data['groups']:
        if not isinstance(group, dict) or not isinstance(group.get('id'), str) or not group['id']:
            raise ValueError('每个分组都要有 id')
        title = str(group.get('title') or '').strip()
        if not title or len(title) > MAX_TITLE:
            raise ValueError(f'分组名称不能为空，也不能超过 {MAX_TITLE} 个字')
        if group['id'] in ids:
            raise ValueError(f'分组 {group["id"]} 重复')
        ids.add(group['id'])
        groups.append({'id': group['id'], 'title': title, 'steps': take(group.get('steps', []))})
    return {'video': video, 'groups': groups, 'hidden': take(data.get('hidden', []))}


def save(station_dir, data, steps):
    """保存分配；只接受当前工艺里的工步，且至少显示一个。"""
    layout = clean(data)
    known = {s['check'] for s in steps}
    unknown = [c for g in layout['groups'] for c in g['steps'] if c not in known]
    unknown += [c for c in layout['hidden'] if c not in known]
    if unknown:
        raise ValueError(f'工艺里没有这些工步：{"、".join(unknown)}')
    if not any(g['steps'] for g in layout['groups']):
        raise ValueError('至少要给本工位分配一个工步')
    path = path_of(station_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(layout, ensure_ascii=False, indent=2) + '\n')
    windows_retry(lambda: tmp.replace(path))
    return load(station_dir, steps)


def reset(station_dir, steps):
    """恢复按工序卡片分组。"""
    path_of(station_dir).unlink(missing_ok=True)
    return default(steps)
