"""对 Orin 的实时运行下发控制指令（设计.md 4.1 第 4 条：启动、暂停、复位、强制跳过、清空缓存、抓拍）。

PC 是控制指令的发起端：Orin 负责采集与判定，PC 只把操作人的指令送过去，并把 Orin
返回的运行状态原样带回来。启动/停止用 Orin 的 live 接口，其余动作走 control 接口。

“启动”是要维持的意图，不是一次性动作：记在 platform_data/stations/<id>/live_intent.json，
Orin 当时不可达就先记下，等它恢复后由后续的状态查询补发启动。
"""
import datetime
import json
from pathlib import Path
from urllib.parse import quote

from app.protocol import get, post
from app.storage import DATA

ACTIONS = ('start', 'stop', 'pause', 'resume', 'reset', 'skip', 'capture', 'clear_cache')
INTENT = 'live_intent.json'


def _base(edges, station_id):
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写')
    return base


def _intent_path(station_id):
    if not station_id or any(c in station_id for c in '/\\.'):
        raise ValueError('无效的工位标识')
    return Path(DATA) / 'stations' / station_id / INTENT


def intent(station_id):
    """上次要求的运行状态（running／stopped）；没点过返回 None。"""
    path = _intent_path(station_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8')).get('state')
    except (OSError, json.JSONDecodeError, AttributeError):
        return None


def remember(station_id, state, by=''):
    """记下“要求运行／停止”，Orin 恢复后据此补发。"""
    path = _intent_path(station_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    record = {'state': state, 'by': str(by or '').strip() or None,
              'at': datetime.datetime.now().astimezone().isoformat(timespec='seconds')}
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)
    return record


def status(edges, station_id, token=None, fetch=None, poster=None, timeout=15):
    """Orin 上该工位的实时运行状态；与记录的意图不一致时顺手补一条启动/停止。"""
    base, path = _base(edges, station_id), quote(station_id, safe='')
    live = (fetch or get)(f'{base}/api/edge/stations/{path}/live', token=token, timeout=timeout)
    wanted = intent(station_id)
    state = str(live.get('state') or '')
    try:
        if wanted == 'running' and state in ('stopped', 'error', 'idle', ''):
            live = (poster or post)(f'{base}/api/edge/stations/{path}/live/start', token=token,
                                    payload={'by': 'PC'}, timeout=30)
        elif wanted == 'stopped' and state not in ('stopped', 'error', 'idle', ''):
            live = (poster or post)(f'{base}/api/edge/stations/{path}/live/stop', token=token, payload={},
                                    timeout=30)
    except ValueError as error:
        # Orin 暂时不可用：状态照实返回，意图留着，恢复后下一次查询会补上。
        live = {**live, 'pending': str(error)}
    return live


def send(edges, station_id, data, token=None, poster=None, timeout=30):
    """把一条控制指令发给 Orin；启动/停止同时记下要维持的意图。"""
    data = data or {}
    action = str(data.get('action') or '').strip()
    if action not in ACTIONS:
        raise ValueError(f'action 必须是 {ACTIONS} 之一')
    base, path = _base(edges, station_id), quote(station_id, safe='')
    url = f'{base}/api/edge/stations/{path}'
    if action in ('start', 'stop'):
        remember(station_id, 'running' if action == 'start' else 'stopped', data.get('by'))
    if action == 'start':
        target, payload = f'{url}/live/start', {'by': str(data.get('by') or '').strip() or 'PC'}
    elif action == 'stop':
        target, payload = f'{url}/live/stop', {}
    else:
        target, payload = f'{url}/control', {**data, 'action': action}
    try:
        live = (poster or post)(target, token=token, payload=payload, timeout=timeout)
    except ValueError as error:
        if action in ('start', 'stop'):
            return {'sent': {'action': action}, 'pending': True, 'error': str(error), 'live': {'state': 'stopped'}}
        raise
    return {'sent': {'action': action}, 'live': live}
