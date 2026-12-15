"""看板侧的 Orin 接入：保存上报的状态、画面、事件、轮记录和关键帧。

只收不发：看板不向 Orin 下命令。下发工单、模型与换型都在 PC 工程端完成，
看板显示 Orin 实际上线的版本。
"""
import threading
import time
from pathlib import Path

from board.records import cycles
from board.reporting.events import EventHub
from board.station import stations

MAX_JPEG_BYTES = 3 * 1024 * 1024
RUNTIME_STATES = {'starting', 'loading', 'running', 'stopped', 'error'}


def jpeg_bytes(data):
    if not isinstance(data, bytes) or not 2 < len(data) <= MAX_JPEG_BYTES or not data.startswith(b'\xff\xd8'):
        raise ValueError('画面必须是大小不超过 3 MB 的 JPEG')
    return data


class EdgeReceiver:
    """接收 Orin 上报；`status` 给出页面用的连接状态。"""

    def __init__(self, cycle_store, configs, clock=time.monotonic, stale_after_s=15.0):
        self.cycle_store, self.configs = cycle_store, Path(configs)
        self.clock, self.stale_after_s = clock, float(stale_after_s)
        self.hubs, self.statuses, self.contacts = {}, {}, {}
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
                'lastStatus': latest}

    def ingest_status(self, station_id, status):
        stations.load(station_id, self.configs)
        if not isinstance(status, dict) or status.get('state') not in RUNTIME_STATES:
            raise ValueError(f'Orin 运行状态必须是 {sorted(RUNTIME_STATES)} 之一')
        with self.lock:
            self.statuses[station_id] = status
        self._touch(station_id)
        return self.status(station_id)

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
        return {'accepted': True}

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
        if not name.endswith('.jpg') or Path(name).name != name or name.startswith('.') \
                or not any(item.get('file') == name for item in record.get('keyframes', {}).values()):
            raise ValueError('关键帧名不在该轮记录中')
        data = jpeg_bytes(data)
        folder = self.cycle_store.keyframe_dir(station_id, cycle_id)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f'{name}.tmp'
        tmp.write_bytes(data)
        tmp.replace(folder / name)
        self._touch(station_id)
        return {'accepted': True}

    def stop_all(self):
        """服务退出只关闭自身缓存，不影响 Orin 上的生产识别。"""
        return None
