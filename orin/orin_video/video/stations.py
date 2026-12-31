"""视频流服务读取工位配置（只读）：视频源、录像参数、预览节奏与相机凭据。

配置由 PC 下发到检测服务，写在检测服务的 config/pushed/stations/<id>.json；本服务按
--edge-root 指向的同一份文件读取，不做写入，也不改上线版本指针——配置只有一个来源，
两个服务不会各存一份。

边界：只做读取、校验与相机地址拼装；识别、判定、轮记录与合规统计都不在这里。
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import quote

from video.paths import ROOT

SAFE_ID = re.compile(r'[A-Za-z0-9_-]+')
SCHEMA = 'sop.station.v1'
SOURCE_KINDS = ('rtsp', 'mvs', 'usb', 'file')
CAMERA_KINDS = ('rtsp', 'mvs', 'usb')
DECODERS = ('auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*')
RUNTIME_DEFAULTS = {'sampleIntervalS': 0.2, 'sampleEveryFrames': None, 'judgeEveryS': 1.0, 'device': 'cpu', 'engines': {},
                    'previewFps': 8, 'previewWidth': 960, 'reconnectS': 5.0}
CONFIG_ROOT = ROOT / 'config'


def folder(root=CONFIG_ROOT):
    """工位配置文件所在目录（<配置根>/pushed/stations）。"""
    return Path(root) / 'pushed' / 'stations'


def path_of(station_id, root=CONFIG_ROOT):
    """工位配置文件路径；工位标识不合法时抛 ValueError。"""
    if not SAFE_ID.fullmatch(station_id or ''):
        raise ValueError('无效的工位标识')
    return folder(root) / f'{station_id}.json'


def list_ids(root=CONFIG_ROOT):
    """所有工位标识，按名称排序；不合规的文件名直接忽略。"""
    return sorted(p.stem for p in folder(root).glob('*.json') if SAFE_ID.fullmatch(p.stem))


def load(station_id, root=CONFIG_ROOT):
    """读一个工位配置；文件不存在抛 KeyError，id 与文件名不一致抛 ValueError。"""
    path = path_of(station_id, root)
    if not path.exists():
        raise KeyError(f'工位 {station_id}')
    station = json.loads(path.read_text(encoding='utf-8'))
    if station.get('id') != station_id:
        raise ValueError(f'工位文件 {path.name} 的 id 与文件名不一致')
    return station


def runtime(station):
    """取预览与重连节奏参数，缺项用 RUNTIME_DEFAULTS 补齐。"""
    return {**RUNTIME_DEFAULTS, **station.get('runtime', {})}


def errors(station):
    """该工位能不能由视频流服务接手：只看标识、视频源与录像参数。"""
    found = []
    if station.get('schemaVersion') != SCHEMA:
        found.append(f'schemaVersion 必须是 {SCHEMA}')
    if not SAFE_ID.fullmatch(str(station.get('id', ''))):
        found.append('id 只能含字母、数字、- 和 _')
    found += source_errors(station.get('source'))
    found += recording_errors(station.get('recording'))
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


def secrets_path(station_id, data_root):
    """工位相机凭据文件的位置（platform_data 下，不进 git）。"""
    return Path(data_root) / station_id / 'secrets.json'


def credentials(station, data_root, environ=None):
    """取工位相机的 (用户名, 密码)：先环境变量，再 secrets.json；都没有抛 ValueError。"""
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
    """把 RTSP 地址模板里的占位换成真实凭据；返回的地址含密码，不要写日志。"""
    url = station['source']['url']
    if '{user}' not in url and '{password}' not in url:
        return url
    user, password = credentials(station, data_root, environ)
    return url.replace('{user}', quote(user, safe='')).replace('{password}', quote(password, safe=''))


from video.recorder import recording_errors  # noqa: E402  （放在末尾：recorder 只依赖 settings/storage，不会循环）
