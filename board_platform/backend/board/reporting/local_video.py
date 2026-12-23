"""Orin 服务异常或未启动时，看板直接按 PC 下发的工位视频源显示画面。

只在 Orin 未正常运行时启用：Orin 恢复后自动停掉本地取流，避免与 Orin 争抢相机。
录像源优先用 PC 下发时附带的 videoPath（本机可访问），否则按 video 指纹从 PC 下载缓存。
相机账号与 Orin 一致：优先环境变量 <credentials>_USER / <credentials>_PASSWORD，
其次 platform_data/stations/<工位>/secrets.json。
"""
import json
import os
import shutil
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

from board.station import stations

try:
    import cv2
except ImportError:  # 没装 OpenCV 时看板仍可运行，只是本地视频源不可用
    cv2 = None


class LocalVideo:
    """按工位管理本地视频源取流线程；只在 Orin 不可用时启动。"""

    def __init__(self, configs, data_root, pc_url=None, playback=None):
        self.configs, self.data_root = Path(configs), Path(data_root)
        self.pc_url = pc_url.rstrip('/') if pc_url else None
        self.playback = playback
        self.lock, self.workers = threading.RLock(), {}

    def ensure(self, station_id, station, active, pc_url=None):
        """active=True 启动或复用该工位的本地取流，False 停掉；返回给页面看的状态。"""
        with self.lock:
            worker = self.workers.get(station_id)
            if not active:
                if worker is not None:
                    self.workers.pop(station_id, None)
                    worker.stop()
                return {'mode': 'none', 'available': False}
            key = json.dumps(station.get('source'), sort_keys=True, ensure_ascii=False)
            if worker is not None and worker.key != key:
                self.workers.pop(station_id, None)
                worker.stop()
                worker = None
            url = self.pc_url or (pc_url.rstrip('/') if pc_url else None)
            if worker is None:
                worker = _Worker(station_id, station, key, self.data_root, url, playback=self.playback)
                self.workers[station_id] = worker
            elif url and not worker.pc_url:
                worker.pc_url = url
            return worker.status()

    def frame(self, station_id):
        with self.lock:
            worker = self.workers.get(station_id)
        return worker.frame() if worker is not None else (None, -1)

    def stop_all(self):
        with self.lock:
            workers = list(self.workers.values())
            self.workers.clear()
        for worker in workers:
            worker.stop()


class _Worker:
    """一个工位的本地视频源：打开配置的相机或录像，持续把最新一帧编码成 JPEG。"""

    def __init__(self, station_id, station, key, data_root, pc_url, playback=None):
        self.station_id, self.key, self.data_root, self.pc_url = station_id, key, Path(data_root), pc_url
        self.playback = playback
        self.source = station.get('source') or {}
        runtime = stations.runtime(station)
        self.fps = max(1.0, float(runtime['previewFps']))
        self.width = int(runtime['previewWidth'])
        self.reconnect_s = max(0.2, float(runtime['reconnectS']))
        self.cond = threading.Condition()
        self.jpeg, self.seq = None, 0
        self.state, self.error = 'connecting', None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.loop, name=f'local-video-{station_id}', daemon=True)
        self.thread.start()

    def status(self):
        with self.cond:
            state, error = self.state, self.error
        return {'mode': 'local', 'source': self.source.get('kind'), 'state': state,
                'available': state in ('connecting', 'streaming'), 'error': error}

    def frame(self):
        with self.cond:
            return self.jpeg, self.seq

    def _put(self, data):
        with self.cond:
            self.jpeg, self.seq = data, self.seq + 1
            self.cond.notify_all()

    def _set(self, state, error=None):
        with self.cond:
            self.state, self.error = state, error

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=2)

    def loop(self):
        while not self.stop_event.is_set():
            cap = None
            try:
                cap = self._open()
                if cap is None or not cap.isOpened():
                    raise ValueError(self._open_error or '无法打开视频源')
                self._set('streaming')
                kind = self.source.get('kind')
                source_fps = cap.get(cv2.CAP_PROP_FPS) if kind == 'file' else 0
                frame_wait = 1.0 / source_fps if source_fps and source_fps > 0.1 else 0
                emit_interval = 1.0 / self.fps
                last_emit = 0.0
                duration = (cap.get(cv2.CAP_PROP_FRAME_COUNT) / source_fps
                            if kind == 'file' and source_fps and source_fps > 0.1 else None)
                cap, version = self._sync_seek(cap, kind, duration, initial=True)
                while not self.stop_event.is_set():
                    started = time.monotonic()
                    if kind == 'file' and self.playback is not None:
                        cap, version = self._sync_seek(cap, kind, duration, version=version)
                    ok, frame = cap.read()
                    if not ok:
                        if kind == 'file' and self.source.get('loop', True):
                            cap.release()
                            cap = self._open()
                            if cap is None or not cap.isOpened():
                                raise ValueError('无法重新打开录像')
                            cap, version = self._sync_seek(cap, kind, duration, version=version)
                            continue
                        raise ValueError('录像已播放结束' if kind == 'file' else '视频流中断')
                    now = time.monotonic()
                    if kind == 'file' and self.playback is not None:
                        pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
                        self.playback.touch(self.station_id, pos_ms / 1000 if pos_ms else 0.0, duration)
                    if now - last_emit >= emit_interval - 1e-3:
                        data = self._encode(frame)
                        if data is not None:
                            self._put(data)
                            last_emit = now
                    if frame_wait:
                        left = frame_wait - (time.monotonic() - started)
                        if left > 0:
                            self.stop_event.wait(left)
            except Exception as error:  # 源打不开或掉线：记录原因并按重连节奏重试
                if self.stop_event.is_set():
                    break
                self._set('error', str(error))
                self.stop_event.wait(self.reconnect_s)
            finally:
                if cap is not None:
                    cap.release()

    def _sync_seek(self, cap, kind, duration, version=None, initial=False):
        """录像播放跟随看板进度：首次按当前进度定位，之后只在快进/跳转(version 变化)时顺序跳帧。"""
        if kind != 'file' or self.playback is None:
            return cap, version
        try:
            state = self.playback.state(self.station_id)
        except (KeyError, ValueError):
            return cap, version
        if not state or state.get('kind') != 'replay':
            return cap, version
        target = state.get('positionS')
        if target is None:
            return cap, version
        current_version = state.get('version')
        if initial or current_version != version:
            cap = self._skip_to(cap, float(target), duration)
            return cap, current_version
        return cap, version

    def _skip_to(self, cap, target, duration):
        """HEVC 录像 OpenCV seek 会跳错/读失败，改为顺序 grab 跳过，不解码。"""
        target = max(0.0, float(target))
        if duration and target >= duration:
            target = max(0.0, duration - 0.05)
        pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
        current = pos_ms / 1000 if pos_ms else 0.0
        if target < current - 1.0:
            cap.release()
            cap = self._open()
            if cap is None or not cap.isOpened():
                raise ValueError('无法重新打开录像')
            current = 0.0
        while current < target - 0.02:
            if self.stop_event.is_set():
                return cap
            if not cap.grab():
                if self.source.get('loop', True):
                    cap.release()
                    cap = self._open()
                    if cap is None or not cap.isOpened():
                        raise ValueError('无法重新打开录像')
                    current = 0.0
                    continue
                break
            pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            current = pos_ms / 1000 if pos_ms else 0.0
        return cap

    def _open(self):
        self._open_error = None
        if cv2 is None:
            self._open_error = '看板端未安装 OpenCV，无法显示本地视频源'
            return None
        kind = self.source.get('kind')
        if kind == 'file':
            return cv2.VideoCapture(str(self._video_file()))
        if kind == 'rtsp':
            transport = self.source.get('transport', 'tcp')
            os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = f'rtsp_transport;{transport}'
            return cv2.VideoCapture(self._rtsp_url(), cv2.CAP_FFMPEG)
        if kind == 'usb':
            cap = cv2.VideoCapture(self.source.get('device'))
            if cap.isOpened():
                if self.source.get('fourcc'):
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*self.source['fourcc']))
                for key, prop in (('width', cv2.CAP_PROP_FRAME_WIDTH), ('height', cv2.CAP_PROP_FRAME_HEIGHT),
                                  ('fps', cv2.CAP_PROP_FPS)):
                    if self.source.get(key):
                        cap.set(prop, self.source[key])
            return cap
        if kind == 'mvs':
            self._open_error = 'MVS 工业相机直连 Orin，看板端无法直接取流'
            return None
        self._open_error = f'不支持的视频源类型：{kind}'
        return None

    def _video_file(self):
        sha = self.source.get('video')
        safe = ''.join(c for c in str(sha or '') if c in '0123456789abcdefABCDEF')[:64] or 'video'
        uploaded = self.data_root / 'videos' / f'{safe}.video'
        if uploaded.is_file() and uploaded.stat().st_size > 0:
            return uploaded
        local = self.source.get('videoPath')
        if local:
            path = Path(local)
            if path.is_file():
                return path
        if not sha:
            raise ValueError('录像源缺少录像指纹')
        cache = self.data_root / 'sources' / f'{safe}.video'
        if cache.is_file() and cache.stat().st_size > 0:
            return cache
        if not self.pc_url:
            raise ValueError('找不到录像文件：请把录像放到看板可访问的位置，或启动看板时配置 --pc-url')
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix('.video.tmp')
        url = f'{self.pc_url}/api/videos/{quote(str(sha), safe="")}/file'
        with urllib.request.urlopen(url, timeout=60) as response, open(tmp, 'wb') as handle:
            shutil.copyfileobj(response, handle, 1 << 20)
        tmp.replace(cache)
        return cache

    def _rtsp_url(self):
        url = str(self.source.get('url', ''))
        if '{user}' not in url and '{password}' not in url:
            return url
        name = self.source.get('credentials')
        environ = os.environ
        if name and f'{name}_PASSWORD' in environ:
            user, password = environ.get(f'{name}_USER', 'admin'), environ[f'{name}_PASSWORD']
        else:
            path = self.data_root / 'stations' / self.station_id / 'secrets.json'
            if not path.exists():
                raise ValueError(f'看板缺少相机账号：设置环境变量 {name}_USER/{name}_PASSWORD 或 {path}')
            data = json.loads(path.read_text(encoding='utf-8'))
            user, password = data.get('user', 'admin'), data['password']
        return url.replace('{user}', quote(user, safe='')).replace('{password}', quote(password, safe=''))

    def _encode(self, frame):
        height, width = frame.shape[:2]
        if width > self.width:
            frame = cv2.resize(frame, (self.width, max(1, int(height * self.width / width))),
                               interpolation=cv2.INTER_AREA)
        ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return buffer.tobytes() if ok else None
