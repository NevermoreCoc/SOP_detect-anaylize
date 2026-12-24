"""看板侧的 Orin 接入：保存上报的状态、画面、事件、轮记录和关键帧。

只收不发：看板不向 Orin 下命令。下发工单、模型与换型都在 PC 工程端完成，
看板显示 Orin 实际上线的版本。
"""
import math
import re
import threading
import time
from pathlib import Path

from board.records import cycles
from board.reporting.events import EventHub
from board.station import display, stations

MAX_JPEG_BYTES = 3 * 1024 * 1024
MAX_LIVE_KEYFRAMES = 200
LIVE_CYCLE = re.compile(r'[A-Za-z0-9-]{1,40}')
RUNTIME_STATES = {'starting', 'loading', 'running', 'stopped', 'error'}


def jpeg_bytes(data):
    if not isinstance(data, bytes) or not 2 < len(data) <= MAX_JPEG_BYTES or not data.startswith(b'\xff\xd8'):
        raise ValueError('画面必须是大小不超过 3 MB 的 JPEG')
    return data


def is_jpeg_name(name):
    return name.endswith('.jpg') and Path(name).name == name and not name.startswith('.')


def keyframe_key(name):
    """由文件名还原步骤 key：`check__target.jpg` → `check@target`。"""
    if not is_jpeg_name(name):
        raise ValueError('无效的关键帧名')
    return name[:-len('.jpg')].replace('__', '@')


class EdgeReceiver:
    """接收 Orin 上报；`status` 给出页面用的连接状态。"""

    def __init__(self, cycle_store, configs, clock=time.monotonic, stale_after_s=15.0):
        self.cycle_store, self.configs = cycle_store, Path(configs)
        self.clock, self.stale_after_s = clock, float(stale_after_s)
        self.hubs, self.statuses, self.contacts = {}, {}, {}
        self.previews, self.videos = {}, {}
        self.live_frames = {}   # 工位 -> 当前一轮的 {cycle, frames: {key: {t, v, jpeg}}}
        # 版本号从启动时刻起递增：看板重启后仍比之前大，浏览器不会拿旧缓存当新图
        self.live_version = int(time.time())
        self.lock = threading.RLock()

    def hub(self, station_id):
        with self.lock:
            return self.hubs.setdefault(station_id, EventHub())

    def _touch(self, station_id):
        with self.lock:
            self.contacts[station_id] = self.clock()

    def status(self, station_id):
        with self.lock:
            latest = self.statuses.get(station_id)
            contacted = self.contacts.get(station_id)
        fresh = contacted is not None and self.clock() - contacted <= self.stale_after_s
        if latest is not None and fresh:
            return {**latest, 'transport': 'edge', 'connection': 'connected'}
        return {'state': 'disconnected', 'transport': 'edge', 'connection': 'disconnected',
                'error': '等待 Orin 上报' if latest is None else 'Orin 上报已中断',
                'lastStatus': latest,
                'lastContactAgeS': None if contacted is None else round(self.clock() - contacted, 1)}

    def ingest_status(self, station_id, status):
        stations.load(station_id, self.configs)
        if not isinstance(status, dict) or status.get('state') not in RUNTIME_STATES:
            raise ValueError(f'Orin 运行状态必须是 {sorted(RUNTIME_STATES)} 之一')
        with self.lock:
            self.statuses[station_id] = status
        self._touch(station_id)
        cycle = status.get('cycle')
        if status['state'] != 'running' or (isinstance(cycle, dict) and cycle.get('state') != 'running'):
            self.hub(station_id).last_state = None   # Orin 重启等情况收不到轮结束事件，以心跳为准
        # 心跳响应带回本机显示偏好（画面旋转角度），Orin 据此先旋转预览画面再画框，标签保持正向
        return {**self.status(station_id), 'display': display.load(self.cycle_store.station_dir(station_id))}

    def ingest_event(self, station_id, event):
        stations.load(station_id, self.configs)
        if not isinstance(event, dict) or not isinstance(event.get('type'), str) or not event['type']:
            raise ValueError('Orin 事件需要非空的 type')
        if event.get('station') not in (None, station_id):
            raise ValueError('事件工位与接口路径不一致')
        self._touch(station_id)
        self.hub(station_id).publish({**event, 'station': station_id})
        return {'accepted': True}

    def ingest_preview(self, station_id, data):
        stations.load(station_id, self.configs)
        self._touch(station_id)
        self.hub(station_id).put_jpeg(jpeg_bytes(data))
        with self.lock:
            self.previews[station_id] = self.clock()
        return {'accepted': True}

    def ingest_video(self, station_id, data):
        """Orin 独立推流的原始实时画面（不依赖检测判定是否运行，也不代表识别服务在线）。"""
        stations.load(station_id, self.configs)
        data = jpeg_bytes(data)
        with self.lock:
            previous = self.videos.get(station_id)
            seq = (previous['seq'] + 1) if previous else 1
            self.videos[station_id] = {'jpeg': data, 'seq': seq, 'at': self.clock()}
        return {'accepted': True}

    def preview_fresh(self, station_id, max_age=3.0):
        with self.lock:
            at = self.previews.get(station_id)
        return at is not None and self.clock() - at <= max_age

    def video_fresh(self, station_id, max_age=3.0):
        with self.lock:
            item = self.videos.get(station_id)
        return bool(item and self.clock() - item['at'] <= max_age)

    def video_frame(self, station_id):
        with self.lock:
            item = self.videos.get(station_id)
        return (item['jpeg'], item['seq']) if item else (None, -1)

    def ingest_cycle(self, station_id, cycle_id, record):
        stations.load(station_id, self.configs)
        if not isinstance(record, dict) or record.get('id') != cycle_id or record.get('station') != station_id:
            raise ValueError('轮记录的 id、station 必须与接口路径一致')
        if record.get('schemaVersion') != cycles.SCHEMA or record.get('source') not in cycles.SOURCES:
            raise ValueError(f'Orin 只能上报 {cycles.SCHEMA} 的 live 或 replay 轮记录')
        self._touch(station_id)
        return self.cycle_store.ingest(record)

    def ingest_keyframe(self, station_id, cycle_id, name, data):
        record = self.cycle_store.find(station_id, cycle_id)
        if not is_jpeg_name(name) or not any(item.get('file') == name for item in record.get('keyframes', {}).values()):
            raise ValueError('关键帧名不在该轮记录中')
        data = jpeg_bytes(data)
        folder = self.cycle_store.keyframe_dir(station_id, cycle_id)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f'{name}.tmp'
        tmp.write_bytes(data)
        tmp.replace(folder / name)
        self._touch(station_id)
        return {'accepted': True}

    def ingest_live_keyframe(self, station_id, cycle, name, t, data):
        """轮进行中刚完成的步骤的关键帧：只存内存、只留当前一轮；正式证据仍随轮记录上传。"""
        stations.load(station_id, self.configs)
        if not LIVE_CYCLE.fullmatch(cycle):
            raise ValueError('轮标识只能是 1–40 个字母、数字或 -')
        key = keyframe_key(name)
        try:
            t = float(t)
        except (TypeError, ValueError):
            t = -1.0
        if not math.isfinite(t) or t < 0:
            raise ValueError('关键帧时刻 t 必须是有限的非负数')
        data = jpeg_bytes(data)
        with self.lock:
            current = self.live_frames.get(station_id)
            if current and current['previous'] == cycle:     # 上一轮迟到的图，不能把本轮已收到的换掉
                return {'accepted': False}
            if current is None or current['cycle'] != cycle:
                current = self.live_frames[station_id] = {'cycle': cycle, 'previous': current and current['cycle'],
                                                          'frames': {}}
            frames = current['frames']
            if key not in frames and len(frames) >= MAX_LIVE_KEYFRAMES:
                raise ValueError(f'每轮最多 {MAX_LIVE_KEYFRAMES} 张实时关键帧')
            self.live_version += 1
            version = self.live_version
            frames[key] = {'t': t, 'v': version, 'jpeg': data}
        self._touch(station_id)
        self.hub(station_id).publish({'type': 'keyframe', 'station': station_id, 'cycle': cycle,
                                      'key': key, 't': t, 'v': version})
        return {'accepted': True}

    def live_keyframes(self, station_id):
        """当前一轮已收到的关键帧清单（不含图片）；没有时为 None。"""
        with self.lock:
            current = self.live_frames.get(station_id)
            return current and {'cycle': current['cycle'],
                                'frames': {k: {'t': f['t'], 'v': f['v']} for k, f in current['frames'].items()}}

    def live_keyframe(self, station_id, cycle, name):
        key = keyframe_key(name)
        with self.lock:
            current = self.live_frames.get(station_id)
            if current is None or current['cycle'] != cycle or key not in current['frames']:
                raise KeyError(name)
            return current['frames'][key]['jpeg']

    def stop_all(self):
        """服务退出只关闭自身缓存，不影响 Orin 上的生产识别。"""
        return None
