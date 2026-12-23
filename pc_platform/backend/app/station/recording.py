"""工位录像设置：推荐档位、校验与保存（写进工位配置的 recording 段，随“下发换型”到 Orin）。

录像本身在 Orin 上做（orin_edge/edge/capture/recorder.py），这里只编排参数。校验口径与 Orin 的
recording_errors 一致，Orin 收到后还会再校验一遍。

档位（用户 2026-12-15 认可“标准”为缺省）：兼顾再训练、追溯和链路负担。
- standard 标准：10 帧/秒（与识别采样同频）、宽 1224（MV-CS050 原图一半，检测模型输入 640 不损失信息）、
  4 Mbps（约 1.8 GB/小时）、配额 20 GB（约 11 小时，Orin 自带 eMMC 也放得下）
- compact 省空间：5 帧/秒、宽 816、1.5 Mbps（约 0.7 GB/小时），只为追溯时选
- hd 高清：15 帧/秒、原图尺寸、12 Mbps（约 5.4 GB/小时），需要 NVMe 硬盘，配额 200 GB
拉取到 PC 的缺省规则：NG、待复核全要，OK 轮抽 10%，每轮前后各多留 5 秒。
"""
import app.configs
from app.station import stations

PRESETS = {
    'standard': {'label': '标准（推荐）', 'fps': 10, 'width': 1224, 'bitrateKbps': 4000, 'quotaGB': 20, 'segmentS': 300},
    'compact': {'label': '省空间', 'fps': 5, 'width': 816, 'bitrateKbps': 1500, 'quotaGB': 20, 'segmentS': 300},
    'hd': {'label': '高清（需 NVMe）', 'fps': 15, 'width': None, 'bitrateKbps': 12000, 'quotaGB': 200, 'segmentS': 300},
}
DEFAULT_PRESET = 'standard'
PULL_DEFAULTS = {'results': ['ng', 'review'], 'okFraction': 0.1, 'marginS': 5}
BACKENDS = ('auto', 'gstreamer-nv', 'opencv')
FIELDS = ('enabled', 'fps', 'width', 'bitrateKbps', 'quotaGB', 'segmentS', 'keyframeEveryS', 'backend', 'dir')


def recording_errors(recording):
    """与 Orin 同口径的 recording 段校验；None 表示不录。"""
    if recording is None:
        return []
    if not isinstance(recording, dict):
        return ['recording 必须是对象']
    found = []
    if not isinstance(recording.get('enabled', False), bool):
        found.append('recording.enabled 必须是 true 或 false')
    for key in ('fps', 'quotaGB', 'segmentS', 'keyframeEveryS'):
        value = recording.get(key)
        if value is not None and (type(value) not in (int, float) or value <= 0):
            found.append(f'recording.{key} 必须是正数')
    bitrate = recording.get('bitrateKbps')
    if bitrate is not None and (type(bitrate) is not int or bitrate <= 0):
        found.append('recording.bitrateKbps 必须是正整数（千比特/秒）')
    segment = recording.get('segmentS')
    if type(segment) in (int, float) and 0 < segment < 10:
        found.append('recording.segmentS 不能小于 10 秒')
    width = recording.get('width')
    if width is not None and (type(width) is not int or width < 160 or width % 2):
        found.append('recording.width 必须是不小于 160 的偶数，或留空（按相机原尺寸录）')
    if recording.get('backend', 'auto') not in BACKENDS:
        found.append(f'recording.backend 必须是 {BACKENDS} 之一')
    folder = recording.get('dir')
    if folder is not None and not (isinstance(folder, str) and folder.strip()):
        found.append('recording.dir 必须是目录路径，或留空')
    unknown = [k for k in recording if k not in FIELDS]
    if unknown:
        found.append(f'recording 不认识的字段：{unknown}')
    return found


def gb_per_hour(bitrate_kbps):
    """码率 → 每小时大致占用（GB）。"""
    return bitrate_kbps * 1000 / 8 * 3600 / 1024 ** 3


def save(station_id, recording, root=app.configs.CONFIG_ROOT):
    """只改工位配置的 recording 段，其余原样保留；校验不过不落盘。width 显式传 null 表示原尺寸。"""
    station = stations.load(station_id, root)
    if not isinstance(recording, dict):
        raise ValueError('recording 必须是对象')
    clean = {k: v for k, v in recording.items() if k in FIELDS and v != '' and (v is not None or k == 'width')}
    problems = recording_errors(clean)
    if problems:
        raise ValueError('；'.join(problems))
    with stations.LOCK:
        stations.save({**station, 'recording': clean}, root)
    return clean


def view():
    """给页面的档位与拉取缺省值。"""
    return {'presets': [{'id': k, **v, 'gbPerHour': round(gb_per_hour(v['bitrateKbps']), 2)} for k, v in PRESETS.items()],
            'default': DEFAULT_PRESET, 'pull': PULL_DEFAULTS}
