"""视频流服务的进程级可调参数：默认读取检测服务 config/local/.env 的同一份文件。

两个服务跑在同一台 Orin 上，共用一份配置：工位配置、录像目录、看板地址和相机凭据
都只在检测服务那份 .env 里维护，这里不另存一份，避免两边不一致。
serve.py 用环境变量 VIDEO_ENV 指向该文件；只写要覆盖的项，缺项用本文件的 DEFAULTS。

.env 每行一个 KEY=VALUE（KEY 为「分组_参数」大写，如 SERVER_HOST、LIVE_KEYFRAME_EVERY_S），
# 开头为注释，值可用单/双引号包住；列表用逗号分隔（如 SERVER_AUTOSTART=station40,station41）。
只放运行时与识别算法的可调参数（采样之外的节奏、上报重试与超时、去抖阈值）。
同一文件里还可以写进程环境用的凭据与令牌（相机账号 HIK_*_USER/HIK_*_PASSWORD、SOP_EDGE_TOKEN）：
systemd 用 EnvironmentFile 把整份文件注入环境，这里解析时跳过这些键，不进入 SETTINGS。
业务判据（检查项、区域、证据等级、`max_tolerated_gap_s`、标准耗时）在
config/pushed/published/recipes 与 config/pushed/vocabulary.json 的 recognition 段，
不在这里；DEFAULTS 里的数值是代码侧兜底节奏，不构成业务结论。改完重启服务生效。

写错了（未知参数、非数字、非正数、重复键）直接抛 ValueError，避免拼错后静默失效。
"""
import json
import os
import re
from copy import deepcopy
from pathlib import Path

from video.paths import ROOT

SCHEMA = 'sop.settings.v1'
# 默认读检测服务的 .env；serve.py 在导入前把 VIDEO_ENV 指向 --edge-root 下的真实文件
SETTINGS_PATH = Path(os.environ.get('VIDEO_ENV') or ROOT / 'config' / 'local' / '.env')

DEFAULTS = {
    'server': {
        'host': '0.0.0.0',       # 监听地址；产线局域网访问用 0.0.0.0
        'port': 8780,
        'data': 'platform_data',   # 运营数据目录，相对仓库根
        'configs': 'config',       # 已发布配置根目录，相对仓库根
        'autostart': [],           # 启动时自动开始实时识别的工位 id（视频流服务不读）
        'boardUrl': None,          # 看板服务地址；null 表示不上报
        'videoUrl': 'http://127.0.0.1:8781',   # 检测服务取帧用的本机视频流服务地址（视频流服务自身不读）
    },
    'live': {
        'idleLookbackS': 30.0,     # 轮未开始 / 未结束时的回看窗口
        'keyframeEveryS': 0.5,     # 关键帧间隔
        'manualSpanS': 0.1,        # 人工确认按瞬时处理的时间片
    },
    'recognition': {
        'maxScoreS': 5.0,          # 对齐打分：证据超过这个时长不再加分
        'matchCostS': 0.5,         # 对齐打分：接受一次完成的固定代价
        'occlusionReach': 0.5,     # 手在物体框对角线这个比例内算“在物体上”
    },
    'uplink': {
        'heartbeatS': 2.0,         # 状态心跳间隔
        'retryS': 1.0,             # 上报失败后的重试间隔
        'idleWaitS': 0.5,          # 事件/轮次队列与预览等待的轮询间隔
        'statusTimeoutS': 5.0,     # 状态单次请求超时
        'eventTimeoutS': 5.0,      # 事件单次请求超时
        'previewTimeoutS': 5.0,    # 预览图单次请求超时
        'cycleTimeoutS': 15.0,     # 轮记录上传超时
        'keyframeTimeoutS': 15.0,  # 关键帧上传超时
        'eventQueueSize': 200,     # 事件队列容量，满了丢最旧
    },
    'api': {
        'eventTimeoutS': 10.0,     # SSE / WebSocket 无事件时的保活间隔
    },
    'storage': {
        'retryAttempts': 50,       # 文件被占用时的重试次数
        'retryPauseS': 0.01,
    },
    'recording': {
        'dir': '',                 # 本机录像根目录（如 /mnt/nvme/SOP_videos）；空表示 platform_data/stations/<工位>/recordings
        'requireMount': '',        # 要求必须已挂载的挂载点路径（如 /mnt/nvme）；空表示不校验挂载点
        'minFreePercent': 15.0,    # 录像盘剩余空间低于此百分比时停止写入（0~100 之间，不含边界）
    },
}


def _comment_keys(data):
    """下划线开头的键是给人看的注释（`_comment`、`_comments`），校验时整组忽略。"""
    return {key for key in data if isinstance(key, str) and key.startswith('_')}


def _checked(where, value, fallback):
    """按默认值的类型校验一个参数值，返回规范化后的值。

    数字要求为正数（默认值是整数时还要求是整数）；字符串要求非空；数组要求非空字符串；
    默认值为 null 的（目前只有看板地址）接受 null 或 http(s):// 地址。
    """
    if isinstance(fallback, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f'{where} 必须是数字')
        if value <= 0:
            raise ValueError(f'{where} 必须大于 0')
        if isinstance(fallback, int) and not float(value).is_integer():
            raise ValueError(f'{where} 必须是整数')
        return int(value) if isinstance(fallback, int) else float(value)
    if isinstance(fallback, str):
        # 默认值为空字符串的参数（目前是录像根目录）允许留空，表示“不配置、用代码里的默认位置”
        if not isinstance(value, str) or (not value and fallback):
            raise ValueError(f'{where} 必须是非空字符串')
        return value
    if isinstance(fallback, list):
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            raise ValueError(f'{where} 必须是字符串数组')
        return list(value)
    if fallback is None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.startswith(('http://', 'https://')):
            raise ValueError(f'{where} 必须是 null 或 http(s):// 地址')
        return value
    raise ValueError(f'{where} 的默认值类型不受支持')


def _env_key(section, key):
    """把分组和参数名转成 .env 里的键名：boardUrl -> SERVER_BOARD_URL。"""
    snake = re.sub(r'(?<!^)(?=[A-Z])', '_', key).upper()
    return f'{section.upper()}_{snake}'


ENV_KEYS = {_env_key(section, key): (section, key, fallback)
            for section, values in DEFAULTS.items() for key, fallback in values.items()}

# 同文件里的进程环境凭据（相机账号、接口令牌）：由 systemd 注入环境，不属于 SETTINGS，解析时跳过
ENV_EXTERNAL = re.compile(r'^(SOP_EDGE_TOKEN|[A-Z][A-Z0-9_]*_(USER|PASSWORD))$')


def _unquote(raw, where):
    """解析 .env 的值：支持单/双引号、行尾注释；未加引号时去掉空白后的 # 注释。"""
    raw = raw.strip()
    if raw[:1] in ('"', "'"):
        quote = raw[0]
        out = []
        i = 1
        while i < len(raw):
            char = raw[i]
            if quote == '"' and char == '\\' and i + 1 < len(raw):
                nxt = raw[i + 1]
                out.append({'n': '\n', 't': '\t', '"': '"', '\\': '\\'}.get(nxt, '\\' + nxt))
                i += 2
                continue
            if char == quote:
                rest = raw[i + 1:].strip()
                if rest and not rest.startswith('#'):
                    raise ValueError(f'{where} 引号后有多余内容')
                return ''.join(out)
            out.append(char)
            i += 1
        raise ValueError(f'{where} 引号没有闭合')
    match = re.search(r'\s+#', raw)
    if match:
        raw = raw[:match.start()]
    return raw.strip()


def _env_value(where, raw, fallback):
    """按 DEFAULTS 的类型把 .env 字符串转成对应值，交给 merge 统一校验。"""
    text = _unquote(raw, where)
    if fallback is None:
        return None if text == '' or text.lower() in ('null', 'none') else text
    if isinstance(fallback, list):
        if text == '':
            return []
        if text.startswith('['):
            try:
                return json.loads(text)
            except json.JSONDecodeError as error:
                raise ValueError(f'{where} 不是合法的列表：{error}') from error
        return [item.strip() for item in text.split(',') if item.strip()]
    if isinstance(fallback, int):
        try:
            return int(text)
        except ValueError as error:
            raise ValueError(f'{where} 必须是整数') from error
    if isinstance(fallback, float):
        try:
            return float(text)
        except ValueError as error:
            raise ValueError(f'{where} 必须是数字') from error
    return text


def parse_env(text, where='settings'):
    """把 .env 文本解析成 merge 接受的分组字典。

    空行和 # 注释忽略；相机账号（*_USER/*_PASSWORD）与 SOP_EDGE_TOKEN 是进程环境凭据，跳过；
    其余未知键与重复键报错。
    """
    raw = {}
    seen = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('export '):
            stripped = stripped[7:].lstrip()
        if '=' not in stripped:
            raise ValueError(f'{where}:{lineno} 缺少 KEY=VALUE 里的等号')
        key, value = stripped.split('=', 1)
        key = key.strip()
        if not key:
            raise ValueError(f'{where}:{lineno} 缺少参数名')
        if key in seen:
            raise ValueError(f'{where}:{lineno} 参数 {key} 重复')
        seen.add(key)
        if key not in ENV_KEYS:
            if ENV_EXTERNAL.match(key):
                continue
            raise ValueError(f'{where}:{lineno} 未知参数 {key}；可用参数 {sorted(ENV_KEYS)}')
        section, name, fallback = ENV_KEYS[key]
        raw.setdefault(section, {})[name] = _env_value(f'{where}:{lineno} {key}', value, fallback)
    return raw


def merge(raw, defaults=DEFAULTS, where='settings'):
    """用文件内容覆盖默认值，返回完整的参数表。

    raw 是 parse_env 得到的分组字典，defaults 是 DEFAULTS，where 只用于拼错误
    信息里的位置前缀（测试里可传别的名字）。缺项一律取 DEFAULTS 里的值，所以这里给出
    的数值是代码侧兜底节奏，不是业务判据；业务判据由工艺／工位配置决定。

    校验规则（不通过一律抛 ValueError，避免拼错参数后静默失效）：
    raw 不是对象、schemaVersion 不是 SCHEMA、出现未知分组或未知参数、分组不是对象；
    参数按默认值类型校验——数字为正（默认是整数时还须是整数）、字符串非空、
    数组为非空字符串、看板地址为 null 或 http(s)://。返回值与 DEFAULTS 同构。
    以下划线开头的键（如 `_comments`、`_comment`）是给人看的注释，不参与校验也不进入结果。
    """
    if not isinstance(raw, dict):
        raise ValueError(f'{where} 必须是对象')
    version = raw.get('schemaVersion', SCHEMA)
    if version != SCHEMA:
        raise ValueError(f'{where}.schemaVersion 必须是 {SCHEMA}')
    unknown_sections = sorted(set(raw) - set(defaults) - {'schemaVersion'} - _comment_keys(raw))
    if unknown_sections:
        raise ValueError(f'{where} 有未知分组 {unknown_sections}；可用分组 {sorted(defaults)}')
    merged = {}
    for section, values in defaults.items():
        given = raw.get(section, {})
        if not isinstance(given, dict):
            raise ValueError(f'{where}.{section} 必须是对象')
        unknown = sorted(set(given) - set(values) - _comment_keys(given))
        if unknown:
            raise ValueError(f'{where}.{section} 有未知参数 {unknown}；可用参数 {sorted(values)}')
        merged[section] = {}
        for key, fallback in values.items():
            merged[section][key] = _checked(f'{where}.{section}.{key}', given.get(key, fallback), fallback)
    if 'recording' in merged and 'minFreePercent' in merged['recording']:
        if merged['recording']['minFreePercent'] >= 100:
            raise ValueError(f'{where}.recording.minFreePercent 必须小于 100')
    return merged


def load(path=None):
    """读取 .env 参数文件并返回合并后的完整参数表。

    path 缺省为 SETTINGS_PATH。文件不存在时返回 DEFAULTS 的深拷贝——深拷贝是必要的，
    否则调用方改动自己的副本会连带污染全局默认值。格式或取值不对时抛 ValueError
    （带文件路径和行号，便于定位）。
    """
    path = Path(path or SETTINGS_PATH)
    if not path.exists():
        return deepcopy(DEFAULTS)
    try:
        text = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError as error:
        raise ValueError(f'{path} 不是 UTF-8 文本：{error}') from error
    return merge(parse_env(text, where=str(path)), where=str(path))


SETTINGS = load()   # 导入时载入一次，进程内共享；改配置后要重启服务
