"""工位配置（sop.station.v1）：一个工位跑哪些已发布版本、视频源是什么、运行时参数多少。

职责与位置：edge.main / edge/runtime/manager.py 通过本模块读工位、校验工位、取上线工艺与绑定，
是“配置 → 运行时”的装配入口；文件在 config/pushed/stations/<id>.json，与工艺、绑定一样进 git。
“上线”就是改写这个文件，并往 platform_data/stations/<id>/deployments.jsonl 追加一行，
所以每条轮记录都能追到当时判定所用的版本。
相机密码不写进配置：RTSP 地址里留 {user}、{password} 占位，credentials 给环境变量前缀
（<NAME>_USER / <NAME>_PASSWORD），或读 platform_data 下工位的 secrets.json（不进 git）。
边界：业务判据（检查项、区域、证据等级、阈值）在工艺与绑定里，不在这里。
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import quote

import edge.tools.config
from edge.station.recording import recording_errors
from edge.tools.storage import write_json

SCHEMA = 'sop.station.v1'
SOURCE_KINDS = ('rtsp', 'mvs', 'usb', 'file')
CYCLE_MODES = ('kernel_complete', 'external')
DECODERS = ('auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg')
DEVICES = re.compile(r'auto|cpu|cuda(:\d+)?|\d+')
CLOCK = re.compile(r'([01]\d|2[0-3]):[0-5]\d')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*')
RUNTIME_DEFAULTS = {'sampleIntervalS': 0.2, 'sampleEveryFrames': None, 'judgeEveryS': 1.0, 'device': 'cpu', 'engines': {},
                    'previewFps': 8, 'previewWidth': 960, 'previewStaleS': 1.0, 'predictImgsz': None,
                    'reconnectS': 5.0}


def folder(root=edge.tools.config.CONFIG_ROOT):
    """工位配置文件所在目录（<配置根>/pushed/stations）。"""
    return Path(root) / 'pushed' / 'stations'


def path_of(station_id, root=edge.tools.config.CONFIG_ROOT):
    """工位配置文件路径；异常：工位标识不合法（只允许字母、数字、- 和 _）时抛 ValueError。"""
    if not edge.tools.config.SAFE_ID.fullmatch(station_id or ''):
        raise ValueError('无效的工位标识')
    return folder(root) / f'{station_id}.json'


def list_ids(root=edge.tools.config.CONFIG_ROOT):
    """所有工位标识，按名称排序；不合规的文件名直接忽略，不因此报错。"""
    return sorted(p.stem for p in folder(root).glob('*.json') if edge.tools.config.SAFE_ID.fullmatch(p.stem))


def load(station_id, root=edge.tools.config.CONFIG_ROOT):
    """读一个工位配置。

    异常：文件不存在抛 KeyError（接口据此回 404 语义）；文件里的 id 与文件名不一致抛
    ValueError——配置被手工改错时宁可报错，也不要用一个身份不明的工位跑生产。
    """
    path = path_of(station_id, root)
    if not path.exists():
        raise KeyError(f'工位 {station_id}')
    station = json.loads(path.read_text(encoding='utf-8'))
    if station.get('id') != station_id:
        raise ValueError(f'工位文件 {path.name} 的 id 与文件名不一致')
    return station


def save(station, root=edge.tools.config.CONFIG_ROOT):
    """保存工位配置：先写 .json.tmp 再原子替换，避免断电或并发读写留下半个文件。"""
    write_json(path_of(station['id'], root), station)


def runtime(station):
    """取该工位的运行时参数，缺项用 RUNTIME_DEFAULTS 补齐；不写回配置文件。"""
    return {**RUNTIME_DEFAULTS, **station.get('runtime', {})}


def published(station, root=edge.tools.config.CONFIG_ROOT):
    """取工位当前上线的 (工艺, 工位绑定) 两个不可变版本对象。

    异常：指针指向的版本在本地不存在时抛 KeyError——断网时靠本地已发布版本运行，
    缺版本说明这个工位本来就没部署好。
    """
    d = station['deploy']
    return (edge.tools.config.load('recipes', d['recipe']['id'], d['recipe']['version'], root),
            edge.tools.config.load('bindings', d['binding']['id'], d['binding']['version'], root))


def source_id(station, binding):
    """这路视频在绑定里对应的视频源 id：工位没指定就用绑定里的第一个。

    异常：绑定里没有这个视频源时抛 ValueError——证据必须能归到绑定的某个源上，
    否则识别结果无法与工艺对齐。
    """
    wanted = station.get('sourceId') or binding['sources'][0]['id']
    if wanted not in {s['id'] for s in binding['sources']}:
        raise ValueError(f'工位绑定 {binding["id"]} v{binding["version"]} 没有视频源 {wanted}')
    return wanted


def errors(station, root=edge.tools.config.CONFIG_ROOT):
    """这个工位现在能不能跑：返回问题清单，空列表表示可用。

    检查项：结构版本与标识、上线版本能否加载、绑定与工艺是否配套、视频源、运行时参数、
    轮切分、班次表；以及 developmentTrust 引用的检查项和 runtime.engines 引用的模型
    是否真的存在于工艺／绑定里。只做装配性校验，不评判业务判据是否合理。
    """
    found = []
    if station.get('schemaVersion') != SCHEMA:
        found.append(f'schemaVersion 必须是 {SCHEMA}')
    if not edge.tools.config.SAFE_ID.fullmatch(str(station.get('id', ''))):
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
        checks = {c['id'] for card in recipe['cards'] for c in card['checks']}
        unknown = [c for c in station.get('developmentTrust', []) if c not in checks]
        if unknown:
            found.append(f'developmentTrust 含工艺中不存在的检查项：{unknown}')
        for model in runtime(station)['engines']:
            if model not in binding['models']:
                found.append(f'runtime.engines 的 {model} 不是工位绑定里的模型')
    found += source_errors(station.get('source'))
    found += recording_errors(station.get('recording'))
    found += runtime_errors(station.get('runtime', {}))
    found += cycle_errors(station.get('cycle'))
    for n, shift in enumerate(station.get('shifts', [])):
        if not shift.get('name') or not CLOCK.fullmatch(str(shift.get('start', ''))) \
                or not CLOCK.fullmatch(str(shift.get('end', ''))):
            found.append(f'shifts[{n}] 需要 name 和 HH:MM 格式的 start、end')
    return found


def source_errors(source):
    """校验视频源段：类型、地址、设备、解码器、传输协议、编码。

    特别挡住把密码直接写进 RTSP 地址的写法——凭据只能通过 credentials 指定的
    环境变量或 secrets.json 提供，否则会随配置进 git。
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
            if value is not None and value not in ('off', 'once', 'continuous'):
                found.append(f'source.{key} 只能是 off / once / continuous')
    elif source['kind'] == 'usb':
        device = source.get('device')
        if not ((type(device) is int and device >= 0)
                or (isinstance(device, str) and re.fullmatch(r'/dev/video\d+', device))):
            found.append('source.device 必须是摄像头序号（如 0）或 /dev/videoN 路径')
        for key in ('width', 'height', 'fps'):
            value = source.get(key)
            if value is not None and (type(value) is not int or value <= 0):
                found.append(f'source.{key} 必须是正整数或留空')
        fourcc = source.get('fourcc')
        if fourcc is not None and not (isinstance(fourcc, str) and re.fullmatch(r'[A-Za-z0-9]{4}', fourcc)):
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
    elif not source.get('video'):
        found.append('录像源需要 source.video（登记表里的录像指纹）')
    return found


def runtime_errors(settings):
    """校验运行时参数：采样/判定/预览/重连节奏要正数，设备与引擎映射要合法。

    这些只是节奏参数，业务判据不在这里；给出不合法的值直接报错，避免拼错后静默失效。
    """
    found = []
    merged = {**RUNTIME_DEFAULTS, **settings}
    for key in ('sampleIntervalS', 'judgeEveryS', 'previewFps', 'reconnectS', 'previewStaleS'):
        if not isinstance(merged[key], (int, float)) or merged[key] <= 0:
            found.append(f'runtime.{key} 必须是正数')
    if merged.get('sampleEveryFrames') is not None and \
            (not isinstance(merged['sampleEveryFrames'], int) or merged['sampleEveryFrames'] < 1):
        found.append('runtime.sampleEveryFrames 必须是正整数或 null')
    if not isinstance(merged['previewWidth'], int) or merged['previewWidth'] < 160:
        found.append('runtime.previewWidth 必须是不小于 160 的整数')
    imgsz = merged.get('predictImgsz')
    if imgsz is not None and (not isinstance(imgsz, int) or not 320 <= imgsz <= 1280):
        found.append('runtime.predictImgsz 须是 320～1280 的整数或 null')
    if not DEVICES.fullmatch(str(merged['device'])):
        found.append('runtime.device 须是 auto、cpu、cuda、cuda:0 或 GPU 序号')
    if not isinstance(merged['engines'], dict):
        found.append('runtime.engines 须是 {模型: 引擎文件} 对象')
    return found


def cycle_errors(cycle):
    """校验轮切分段：mode 必须认识；idleTimeoutS / maxDurationS 要么是正数要么留空（null）。"""
    if not isinstance(cycle, dict) or cycle.get('mode') not in CYCLE_MODES:
        return [f'cycle.mode 必须是 {CYCLE_MODES} 之一']
    found = []
    for key in ('idleTimeoutS', 'maxDurationS'):
        value = cycle.get(key)
        if value is not None and (not isinstance(value, (int, float)) or value <= 0):
            found.append(f'cycle.{key} 必须是正数或 null')
    return found


def secrets_path(station_id, data_root):
    """工位相机凭据文件的位置（platform_data 下，不进 git）。"""
    return Path(data_root) / station_id / 'secrets.json'


def credentials(station, data_root, environ=None):
    """取工位相机的 (用户名, 密码)：先环境变量，再 secrets.json。

    参数：station 工位配置（看 source.credentials）；data_root 平台数据目录；
    environ 环境变量映射，缺省用 os.environ（便于测试注入）。
    异常：两处都没有密码时抛 ValueError，并说明该配哪个变量——不从别处猜凭据。
    """
    environ = os.environ if environ is None else environ
    name = station['source'].get('credentials')
    if name and f'{name}_PASSWORD' in environ:
        return environ.get(f'{name}_USER', 'admin'), environ[f'{name}_PASSWORD']
    path = secrets_path(station['id'], data_root)
    if path.exists():
        data = json.loads(path.read_text(encoding='utf-8'))
        return data.get('user', 'admin'), data['password']
    raise ValueError(f'工位 {station["id"]} 缺少相机账号：设置环境变量 {name}_USER/{name}_PASSWORD 或 {path}')


def stream_url(station, data_root, environ=None):
    """把 RTSP 地址模板里的占位换成真实凭据，返回可直接打开的地址。

    返回的这个地址含密码，所以不要写日志、也不要回给页面（describe() 用的是模板地址）。
    异常：缺凭据时由 credentials 抛 ValueError。
    """
    url = station['source']['url']
    if '{user}' not in url and '{password}' not in url:
        return url
    user, password = credentials(station, data_root, environ)
    return url.replace('{user}', quote(user, safe='')).replace('{password}', quote(password, safe=''))


def shift_of(station, clock):
    """某个墙上时刻 "HH:MM" 落在哪个班次，返回班次名；工位没配班次表则返回 None。

    跨零点的班次（start > end）按“过了开始或没到结束”判断；不匹配任何班次也返回 None，
    不硬塞一个默认班次——轮记录里宁可留空也不编造。
    """
    for shift in station.get('shifts', []):
        start, end = shift['start'], shift['end']
        if (start <= clock < end) if start < end else (clock >= start or clock < end):
            return shift['name']
    return None
