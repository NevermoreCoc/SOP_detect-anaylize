"""工位配置里 recording 段的校验（检测服务只校验，不录像）。

录像由视频流服务负责：检测服务不再打开相机、也不写录像文件，但仍要校验 PC 下发的
recording 段，避免坏配置一路通过。真正的录像参数与落盘在 ../orin_video/video/recorder.py。
"""
BACKENDS = ('auto', 'gstreamer-nv', 'opencv')
DEFAULTS = {'fps': 10, 'width': 1224, 'bitrateKbps': 4000, 'quotaGB': 20, 'segmentS': 300, 'keyframeEveryS': 1.0,
            'backend': 'auto', 'dir': None}


def recording_errors(recording):
    """校验工位配置的 recording 段，返回问题清单；None（没配）表示不录像。

    没写的字段用 DEFAULTS；写了的检查类型与范围。没启用时也检查，免得启用那天才发现写错。
    width 写 null 表示按相机原尺寸录。
    """
    if recording is None:
        return []
    if not isinstance(recording, dict):
        return ['recording 必须是对象']
    found = []
    enabled = recording.get('enabled', False)
    if not isinstance(enabled, bool):
        found.append('recording.enabled 必须是 true 或 false')
    for key in ('fps', 'quotaGB', 'segmentS', 'keyframeEveryS'):
        value = recording.get(key)
        if value is not None and (type(value) not in (int, float) or value <= 0):
            found.append(f'recording.{key} 必须是正数')
    if 'bitrateKbps' in recording and (type(recording['bitrateKbps']) is not int or recording['bitrateKbps'] <= 0):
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
        found.append('recording.dir 必须是目录路径，或留空（放在 platform_data 下）')
    return found


def recording_settings(station):
    """工位启用了录像就返回补齐默认值的 recording 段，否则返回 None。配置须已通过 recording_errors。"""
    recording = station.get('recording')
    if not isinstance(recording, dict) or recording.get('enabled') is not True:
        return None
    return {**DEFAULTS, **recording}
