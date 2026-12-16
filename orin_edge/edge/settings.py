"""进程级可调参数：config/settings.json，缺项用本文件的 DEFAULTS。

只放运行时与识别算法的可调参数（采样之外的节奏、上报重试与超时、去抖阈值）。
业务判据（检查项、区域、证据等级、`max_tolerated_gap_s`、标准耗时）在
config/published/recipes 与 config/recognition.json，不在这里；DEFAULTS 里的数值
是代码侧兜底节奏，不构成业务结论。改完重启服务生效。

写错了（未知分组／参数、非数字、非正数）直接抛 ValueError，避免拼错后静默失效。
"""
import json
from copy import deepcopy
from pathlib import Path

from edge.core.paths import ROOT

SCHEMA = 'sop.settings.v1'
SETTINGS_PATH = ROOT / 'config/settings.json'

DEFAULTS = {
    'server': {
        'host': '127.0.0.1',       # 监听地址；产线局域网访问用 0.0.0.0
        'port': 8780,
        'data': 'platform_data',   # 运营数据目录，相对仓库根
        'configs': 'config',       # 已发布配置根目录，相对仓库根
        'autostart': [],           # 启动时自动开始实时识别的工位 id
        'boardUrl': None,          # 看板服务地址；null 表示不上报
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
        'heartbeatS': 2.0,
        'retryS': 1.0,
        'idleWaitS': 0.5,
        'statusTimeoutS': 5.0,
        'eventTimeoutS': 5.0,
        'previewTimeoutS': 5.0,
        'cycleTimeoutS': 15.0,
        'keyframeTimeoutS': 15.0,
        'eventQueueSize': 200,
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


def merge(raw, defaults=DEFAULTS, where='settings'):
    """用文件内容覆盖默认值，返回完整的参数表。

    raw 是从 config/settings.json 读到的对象，defaults 是 DEFAULTS，where 只用于拼错误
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
    return merged


def load(path=None):
    """读取参数文件并返回合并后的完整参数表。

    path 缺省为 SETTINGS_PATH。文件不存在时返回 DEFAULTS 的深拷贝——深拷贝是必要的，
    否则调用方改动自己的副本会连带污染全局默认值。文件存在但不是合法 JSON 时抛
    ValueError（带文件路径，便于定位），其余校验错误与 merge 相同。
    """
    path = Path(path or SETTINGS_PATH)
    if not path.exists():
        return deepcopy(DEFAULTS)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as error:
        # 统一收敛成 ValueError：上层只按“参数不可用”处理，不必区分 JSON 语法错误
        raise ValueError(f'{path} 不是有效的 JSON：{error}') from error
    return merge(raw, where=str(path))


SETTINGS = load()   # 导入时载入一次，进程内共享；改配置后要重启服务
