"""看板录像回放进度：看板是录像播放时间基准，Orin 识别启动和快进时按这里对齐。

实时相机源只返回 kind=live；录像源维护 positionS/durationS/version，播放中按真实时间推进，
快进/跳转会递增 version，Orin 轮询到这里后把录像识别源跳到同一位置。
"""
import threading
import time
from pathlib import Path

from board.station import stations

try:
    import cv2
except ImportError:  # 没装 OpenCV 时仍能记录进度，只是拿不到片长
    cv2 = None


class PlaybackStore:
    def __init__(self, configs, data_root, clock=time.monotonic, wall=time.time):
        self.configs, self.data_root = Path(configs), Path(data_root)
        self.clock, self.wall = clock, wall
        self.lock, self.states = threading.RLock(), {}

    def _file_path(self, station):
        source = station.get('source') or {}
        sha = source.get('video')
        safe = ''.join(c for c in str(sha or '') if c in '0123456789abcdefABCDEF')[:64] or 'video'
        candidates = [self.data_root / 'videos' / f'{safe}.video']
        if source.get('videoPath'):
            candidates.append(Path(source['videoPath']))
        candidates.append(self.data_root / 'sources' / f'{safe}.video')
        for path in candidates:
            if path.is_file() and path.stat().st_size > 0:
                return path
        return None

    def _duration(self, station):
        if cv2 is None:
            return None
        path = self._file_path(station)
        if path is None:
            return None
        cap = cv2.VideoCapture(str(path))
        try:
            if not cap.isOpened():
                return None
            fps, count = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
            return count / fps if fps and fps > 0.1 and count > 0 else None
        finally:
            cap.release()

    def _position(self, item):
        pos = item['base'] + (self.clock() - item['at'])
        duration = item.get('duration')
        if duration and duration > 0:
            pos = pos % duration if item.get('loop', True) else min(max(pos, 0.0), max(0.0, duration - 0.05))
        return max(0.0, pos)

    def state(self, station_id, station=None):
        station = station or stations.load(station_id, self.configs)
        source = station.get('source') or {}
        if source.get('kind') != 'file':
            return {'kind': 'live', 'video': None, 'positionS': None, 'durationS': None,
                    'playing': False, 'version': 0, 'updatedAt': self.wall()}
        video = source.get('video')
        with self.lock:
            item = self.states.get(station_id)
            if item is None or item['video'] != video:
                start = float(source.get('startS', 0.0) or 0.0)
                item = {'video': video, 'base': start, 'at': self.clock(), 'duration': self._duration(station),
                        'loop': source.get('loop', True), 'version': 1, 'updatedAt': self.wall()}
                self.states[station_id] = item
            position = self._position(item)
            duration = item.get('duration')
            return {'kind': 'replay', 'video': item['video'], 'positionS': round(position, 3),
                    'durationS': round(duration, 3) if duration else None, 'playing': True,
                    'version': item['version'], 'updatedAt': item['updatedAt']}

    def touch(self, station_id, position, duration=None):
        """本地播放线程回报实际位置，校准时间基准；不递增 version。"""
        with self.lock:
            item = self.states.get(station_id)
            if item is None:
                return
            if duration and duration > 0:
                item['duration'] = float(duration)
            position = max(0.0, float(position))
            if item.get('duration') and item.get('loop', True):
                position = position % item['duration']
            item['base'], item['at'] = position, self.clock()

    def seek(self, station_id, station=None, position=None, delta=None):
        station = station or stations.load(station_id, self.configs)
        current = self.state(station_id, station)
        if current['kind'] != 'replay':
            raise ValueError('当前工位不是录像回放，不能快进或跳转')
        with self.lock:
            item = self.states[station_id]
            target = float(position) if position is not None else self._position(item) + float(delta or 0)
            duration = item.get('duration')
            if duration and duration > 0:
                target = target % duration if item.get('loop', True) else min(max(target, 0.0), max(0.0, duration - 0.05))
            else:
                target = max(0.0, target)
            item['base'], item['at'] = target, self.clock()
            item['version'] += 1
            item['updatedAt'] = self.wall()
        return self.state(station_id, station)
