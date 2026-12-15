"""工单下发：PC 编排工单，下发到工位的 Orin（设计.md 4.1 第 3 条、6.1 第 3 条）。

工单带工单编号、产品型号、批次、装配顺序和绑定的工艺／工位绑定版本；Orin 收到后切换
对应的 SOP 与检测模型。PC 只登记与下发：工单在 Orin 本地持久化，断网时照旧按本地版本
判定。下发的每条结果都追加到 platform_data/stations/<id>/workorders.jsonl，供“异常
记录”和报表查看。
"""
from urllib.parse import quote

import app.configs
from app.station import stations
from app.protocol import get, post

SCHEMA = 'sop.workorder.v1'


def _version(value, name):
    try:
        ident, version = str(value['id']), int(value['version'])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'{name}需要 id 与正整数 version')
    if not app.configs.SAFE_ID.fullmatch(ident) or version < 1:
        raise ValueError(f'{name}需要 id 与正整数 version')
    return {'id': ident, 'version': version}


def payload(station, data, configs=app.configs.CONFIG_ROOT):
    """下发给 Orin 的工单内容；没指定版本时沿用该工位当前上线的工艺与绑定。"""
    number = str(data.get('number') or '').strip()
    by = str(data.get('by') or '').strip()
    if not number:
        raise ValueError('请填写工单编号')
    if not by:
        raise ValueError('请填写操作人')
    body = {'number': number, 'by': by, 'note': str(data.get('note') or '').strip() or None}
    for key in ('product', 'batch'):
        if str(data.get(key) or '').strip():
            body[key] = str(data[key]).strip()
    sequence = data.get('sequence')
    if sequence is not None:
        if not isinstance(sequence, (int, str)):
            raise ValueError('sequence 须是装配顺序编号')
        body['sequence'] = sequence
    target = station['deploy']
    for key, name in (('recipe', '工艺'), ('binding', '工位绑定')):
        chosen = _version(data[key], name) if data.get(key) else target[key]
        # 只下发已发布的版本；Orin 也按本地已发布版本校验一次。
        app.configs.load('recipes' if key == 'recipe' else 'bindings', chosen['id'], chosen['version'], configs)
        body[key] = chosen
    return body


def fetch(base, station_id, token=None, timeout=15):
    """读 Orin 上当前的工单、历史与操作员。"""
    return get(f'{base}/api/edge/stations/{quote(station_id, safe="")}/workorder',
               token=token, timeout=timeout)


def dispatch(configs, edges, station_id, data, token=None, poster=None, timeout=30):
    """把工单下发到 Orin；成功后返回 Orin 记录的工单与工位视图。"""
    station = stations.load(station_id, configs)
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写，或用 --edge {station_id}=http://主机:端口')
    body = payload(station, data, configs)
    result = (poster or post)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/workorder',
                              token=token, payload=body, timeout=timeout)
    return {'sent': body, 'edge': result}


def operator(station_id, data, edges, token=None, poster=None, timeout=15):
    """设置工位当前操作员（PC 也可以远程登记）。"""
    by, ident = str(data.get('by') or '').strip(), str(data.get('id') or '').strip()
    if not ident:
        raise ValueError('请填写操作员编号')
    if not by:
        raise ValueError('请填写操作人')
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写')
    body = {'id': ident, 'by': by, 'name': str(data.get('name') or '').strip() or None}
    result = (poster or post)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/operator',
                              token=token, payload=body, timeout=timeout)
    return {'sent': body, 'edge': result}
