"""看板侧的工位配置读取与保存（sop.station.v1）。

Layout: config/stations/<id>.json。配置由 PC 下发（`POST /api/board/stations/<id>/config`），
也可先在看板登记（setup.py）。看板自己不发布、不改 Orin 上线的版本：显示时优先用 Orin 上报状态里的 deploy，未连接时退回这份文件。
相机账号不进配置文件：`source.credentials` 指环境变量前缀。
"""
import json
import re
from pathlib import Path

from board.core import config as core_config
from board.storage import read_json, windows_retry

SCHEMA = 'sop.station.v1'
SOURCE_KINDS = ('rtsp', 'mvs', 'usb', 'file')
CYCLE_MODES = ('kernel_complete', 'external')
DECODERS = ('auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg')
DEVICES = re.compile(r'cpu|cuda(:\d+)?|\d+')
USB_DEVICE = re.compile(r'/dev/video\d+')
FOURCC = re.compile(r'[A-Za-z0-9]{4}')
AUTO_MODES = ('off', 'once', 'continuous')
CLOCK = re.compile(r'([01]\d|2[0-3]):[0-5]\d')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*')
RUNTIME_DEFAULTS = {'sampleIntervalS': 0.1, 'judgeEveryS': 1.0, 'device': 'cpu', 'engines': {},
                    'previewFps': 8, 'previewWidth': 960, 'reconnectS': 5.0}


def folder(root=core_config.CONFIG_ROOT):
    return Path(root) / 'stations'


def path_of(station_id, root=core_config.CONFIG_ROOT):
    if not core_config.SAFE_ID.fullmatch(station_id or ''):
        raise ValueError('无效的工位标识')
    return folder(root) / f'{station_id}.json'


def list_ids(root=core_config.CONFIG_ROOT):
    return sorted(p.stem for p in folder(root).glob('*.json') if core_config.SAFE_ID.fullmatch(p.stem))


def load(station_id, root=core_config.CONFIG_ROOT):
    path = path_of(station_id, root)
    if not path.exists():
        raise KeyError(f'工位 {station_id}')
    station = read_json(path)
    if station.get('id') != station_id:
        raise ValueError(f'工位文件 {path.name} 的 id 与文件名不一致')
    return station


def save(station, root=core_config.CONFIG_ROOT):
    """写回工位文件；由 PC 下发（deploy.py）和看板登记（setup.py）调用。"""
    path = path_of(station.get('id'), root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(station, ensure_ascii=False, indent=2) + '\n')
    windows_retry(lambda: tmp.replace(path))
    return station


def runtime(station):
    """Runtime settings with defaults filled in."""
    return {**RUNTIME_DEFAULTS, **station.get('runtime', {})}


def published(station, root=core_config.CONFIG_ROOT):
    """(recipe, binding) the station is deployed with."""
    d = station['deploy']
    return (core_config.load('recipes', d['recipe']['id'], d['recipe']['version'], root),
            core_config.load('bindings', d['binding']['id'], d['binding']['version'], root))


def recipe_steps(recipe):
    """工艺检查项的顺序与展示名（与 Orin 实时节点命名一致），供看板在轮未开始时先列出步骤。"""
    steps = []
    for card in recipe.get('cards', []):
        number, _, rest = card.get('title', '').partition(' · ')
        for check in card.get('checks', []):
            title = check.get('title', check['id'])
            steps.append({'check': check['id'], 'target': None, 'name': f'{number} {title}'.strip(), 'title': title,
                          'card': card.get('id') or number, 'cardTitle': rest or number or title})
    return steps


def source_id(station, binding):
    """The binding source this station's video is evidence for."""
    wanted = station.get('sourceId') or binding['sources'][0]['id']
    if wanted not in {s['id'] for s in binding['sources']}:
        raise ValueError(f'工位绑定 {binding["id"]} v{binding["version"]} 没有视频源 {wanted}')
    return wanted


def errors(station, root=core_config.CONFIG_ROOT):
    """Problems that stop a station from running; empty when it is usable."""
    found = []
    if station.get('schemaVersion') != SCHEMA:
        found.append(f'schemaVersion 必须是 {SCHEMA}')
    if not core_config.SAFE_ID.fullmatch(str(station.get('id', ''))):
        found.append('id 只能含字母、数字、- 和 _')
    if not station.get('name'):
        found.append('缺少工位名称 name')
    deploy = station.get('deploy') or {}
    recipe = binding = None
    try:
        recipe, binding = published(station, root)
    except (KeyError, TypeError, ValueError) as error:
        found.append(f'上线版本无效：{error}' if deploy else '缺少上线版本 deploy')
    if recipe is not None and binding is not None:
        if binding.get('recipeId') and binding['recipeId'] != recipe['id']:
            found.append(f'工位绑定 {binding["id"]} 属于工艺 {binding["recipeId"]}，与上线工艺 {recipe["id"]} 不符')
        try:
            source_id(station, binding)
        except ValueError as error:
            found.append(str(error))
        except (KeyError, IndexError, TypeError):
            found.append(f'工位绑定 {binding["id"]} v{binding["version"]} 没有写视频源 sources')
        checks = {c['id'] for card in recipe['cards'] for c in card['checks']}
        unknown = [c for c in station.get('developmentTrust', []) if c not in checks]
        if unknown:
            found.append(f'developmentTrust 含工艺中不存在的检查项：{unknown}')
        for model in runtime(station)['engines']:
            if model not in binding['models']:
                found.append(f'runtime.engines 的 {model} 不是工位绑定里的模型')
    found += source_errors(station.get('source'))
    found += runtime_errors(station.get('runtime', {}))
    found += cycle_errors(station.get('cycle'))
    for n, shift in enumerate(station.get('shifts', [])):
        if not shift.get('name') or not CLOCK.fullmatch(str(shift.get('start', ''))) \
                or not CLOCK.fullmatch(str(shift.get('end', ''))):
            found.append(f'shifts[{n}] 需要 name 和 HH:MM 格式的 start、end')
    return found


def source_errors(source):
    """视频源校验，取值口径与 Orin（edge/station/stations.py）一致。

    看板不取流，但 PC 下发会先按这里的规则校验再落盘；规则比 Orin 严会把合法
    的现场配置（如 MVS 工业相机）拒在下发之外，所以 mvs／usb 两段照搬 Orin。
    """
    if not isinstance(source, dict) or source.get('kind') not in SOURCE_KINDS:
        return [f'source.kind 必须是 {SOURCE_KINDS} 之一']
    found = []
    if source['kind'] == 'mvs':
        serial = source.get('serial')
        if serial is not None and not (isinstance(serial, str) and serial.strip()):
            found.append('source.serial 必须是非空字符串（相机序列号），或留空')
        for key in ('width', 'height'):
            value = source.get(key)
            if value is not None and (type(value) is not int or value <= 0):
                found.append(f'source.{key} 必须是正整数或留空')
        for key in ('exposureUs', 'fps'):
            value = source.get(key)
            if value is not None and (type(value) not in (int, float) or value <= 0):
                found.append(f'source.{key} 必须是正数或留空')
        gain = source.get('gain')
        if gain is not None and (type(gain) not in (int, float) or gain < 0):
            found.append('source.gain 必须是非负数或留空')
        for key in ('exposureAuto', 'gainAuto'):
            value = source.get(key)
            if value is not None and value not in AUTO_MODES:
                found.append(f'source.{key} 只能是 off / once / continuous')
    elif source['kind'] == 'usb':
        device = source.get('device')
        if not ((type(device) is int and device >= 0)
                or (isinstance(device, str) and USB_DEVICE.fullmatch(device))):
            found.append('source.device 必须是摄像头序号（如 0）或 /dev/videoN 路径')
        for key in ('width', 'height', 'fps'):
            value = source.get(key)
            if value is not None and (type(value) is not int or value <= 0):
                found.append(f'source.{key} 必须是正整数或留空')
        fourcc = source.get('fourcc')
        if fourcc is not None and not (isinstance(fourcc, str) and FOURCC.fullmatch(fourcc)):
            found.append('source.fourcc 必须是 4 个字符，如 MJPG、YUYV')
    elif source['kind'] == 'rtsp':
        url = str(source.get('url', ''))
        if not url.startswith('rtsp://'):
            found.append('source.url 必须以 rtsp:// 开头')
        if re.search(r'rtsp://[^/{}]*:[^/{}@]+@', url):
            found.append('source.url 不能直接写密码，用 {user}:{password} 占位并配置 credentials')
        if ('{password}' in url or '{user}' in url) and not ENV_NAME.fullmatch(str(source.get('credentials', ''))):
            found.append('source.credentials 须是大写的环境变量前缀，如 HIK_STATION40')
        if source.get('decoder', 'auto') not in DECODERS:
            found.append(f'source.decoder 必须是 {DECODERS} 之一')
        if source.get('transport', 'tcp') not in ('tcp', 'udp'):
            found.append('source.transport 必须是 tcp 或 udp')
        if source.get('codec', 'h264') not in ('h264', 'h265'):
            found.append('source.codec 必须是 h264 或 h265（海康相机网页里可查）')
    elif source['kind'] == 'file' and not source.get('video'):
        found.append('录像源需要 source.video（登记表里的录像指纹）')
    return found


def runtime_errors(settings):
    found = []
    merged = {**RUNTIME_DEFAULTS, **settings}
    for key in ('sampleIntervalS', 'judgeEveryS', 'previewFps', 'reconnectS'):
        if not isinstance(merged[key], (int, float)) or merged[key] <= 0:
            found.append(f'runtime.{key} 必须是正数')
    if not isinstance(merged['previewWidth'], int) or merged['previewWidth'] < 160:
        found.append('runtime.previewWidth 必须是不小于 160 的整数')
    if not DEVICES.fullmatch(str(merged['device'])):
        found.append('runtime.device 须是 cpu、cuda、cuda:0 或 GPU 序号')
    if not isinstance(merged['engines'], dict):
        found.append('runtime.engines 须是 {模型: 引擎文件} 对象')
    return found


def cycle_errors(cycle):
    if not isinstance(cycle, dict) or cycle.get('mode') not in CYCLE_MODES:
        return [f'cycle.mode 必须是 {CYCLE_MODES} 之一']
    found = []
    for key in ('idleTimeoutS', 'maxDurationS'):
        value = cycle.get(key)
        if value is not None and (not isinstance(value, (int, float)) or value <= 0):
            found.append(f'cycle.{key} 必须是正数或 null')
    return found


def shift_of(station, clock):
    """Name of the configured shift covering a wall-clock time "HH:MM", or None without a shift table."""
    for shift in station.get('shifts', []):
        start, end = shift['start'], shift['end']
        if (start <= clock < end) if start < end else (clock >= start or clock < end):
            return shift['name']
    return None
