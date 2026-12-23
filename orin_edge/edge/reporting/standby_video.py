"""Orin 独立实时视频推流：不依赖检测/判定运行时，给看板持续推送相机原始画面。

只要 Orin 服务进程在，且工位配置的是相机源（RTSP/MVS/USB），识别运行时没启动、停止或出错时，
这里会自己打开同一个相机源并把原始帧推给看板 `/api/edge/stations/<工位>/video.jpg`。
识别运行时启动前会先停掉该工位的独立推流，避免 MVS/USB 相机被重复打开；运行时正常时看板
显示带检测框的 preview.jpg，运行时不可用时看板自动切到这里的 video.jpg，视频显示不受检测影响。
离线录像源由 PC 下发时上传到看板本机，看板独立播放，不在这里推流。
"""
import logging
import threading
import time
from pathlib import Path
from urllib.parse import quote

from edge.capture.video_source import MvsSource, RtspSource, UsbSource
from edge.reporting.protocol import post
from edge.station import stations
from edge.tools.settings import SETTINGS

log = logging.getLogger('edge.reporting.standby_video')
CAMERA_KINDS = ('rtsp', 'mvs', 'usb')


class StandbyVideo:
    """按工位管理独立视频推流；supervisor 线程在识别运行时不占相机，识别不可用时接手。"""

    def __init__(self, configs, data_root, board_url, token=None, poster=post, settings=None, live=None,
                 active_check=None, poll_s=1.0, clock=time.monotonic):
        self.configs, self.data_root = configs, Path(data_root)
        self.board_url = board_url.rstrip('/') if board_url else None
        self.token, self.poster, self.settings = token, poster or post, settings or SETTINGS
        self.live, self.active_check, self.poll_s, self.clock = live, active_check, poll_s, clock
        self.workers, self.lock = {}, threading.Lock()
        self.stop_event, self.thread = threading.Event(), None

    def start(self):
        if not self.board_url or (self.thread and self.thread.is_alive()):
            return
        self.thread = threading.Thread(target=self._supervise, name='standby-video', daemon=True)
        self.thread.start()

    def stop_all(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        with self.lock:
            workers = list(self.workers.values())
            self.workers.clear()
        for worker in workers:
            worker.stop()

    def stop_station(self, station_id):
        """识别运行时启动前调用：停掉该工位独立推流并等相机句柄释放。"""
        with self.lock:
            worker = self.workers.pop(station_id, None)
        if worker is not None:
            worker.stop()

    def _runtime_active(self, station_id):
        if self.active_check is not None:
            return bool(self.active_check(station_id))
        if self.live is None:
            return False
        with self.live.lock:
            runtime = self.live.runtimes.get(station_id)
        if runtime is None:
            return False
        if getattr(runtime, 'state', None) in ('starting', 'loading', 'running'):
            return True
        thread = getattr(runtime, 'thread', None)
        return bool(thread and thread.is_alive())

    def _supervise(self):
        while not self.stop_event.is_set():
            for station_id in stations.list_ids(self.configs):
                if self.stop_event.is_set():
                    break
                try:
                    station = stations.load(station_id, self.configs)
                    kind = (station.get('source') or {}).get('kind')
                    if kind not in CAMERA_KINDS:
                        continue
                    if self._runtime_active(station_id):
                        self.stop_station(station_id)
                        continue
                    with self.lock:
                        worker = self.workers.get(station_id)
                        if worker is None:
                            worker = _Worker(station_id, station, self.data_root, self.board_url, self.token,
                                             self.poster, self.settings)
                            self.workers[station_id] = worker
                except (KeyError, ValueError, OSError) as error:
                    log.warning('工位 %s 独立视频推流检查失败：%s', station_id, error)
            self.stop_event.wait(self.poll_s)


class _Worker:
    def __init__(self, station_id, station, data_root, board_url, token, poster, settings):
        self.station_id, self.station, self.data_root = station_id, station, data_root
        self.board_url, self.token, self.poster = board_url, token, poster
        runtime = stations.runtime(station)
        self.fps, self.width = runtime['previewFps'], runtime['previewWidth']
        self.reconnect_s = runtime['reconnectS']
        self.timeout_s = settings['uplink']['previewTimeoutS']
        self.stop_event = threading.Event()
        self.source = None
        self.thread = threading.Thread(target=self._loop, name=f'standby-video-{station_id}', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=6)
        source, self.source = self.source, None
        if source is not None:
            try:
                source.close()
            except Exception:
                pass

    def _open(self):
        kind = self.station['source']['kind']
        if kind == 'rtsp':
            return RtspSource(self.station, self.data_root)
        if kind == 'mvs':
            return MvsSource(self.station)
        if kind == 'usb':
            return UsbSource(self.station)
        raise ValueError(f'不支持的相机类型：{kind}')

    def _loop(self):
        while not self.stop_event.is_set():
            source = None
            try:
                source = self._open()
                self.source = source
                every = 1.0 / self.fps
                next_frame, last = 1, -1e9
                while not self.stop_event.is_set():
                    got = source.frame_at_or_after(0.0, timeout=0.5, frame_min=next_frame)
                    if got is None:
                        continue
                    frame, t, frame_no = got
                    next_frame = frame_no + 1
                    if t - last < every - 1e-6:
                        continue
                    data = self._encode(frame)
                    if data:
                        self._post(data)
                    last = t
            except Exception as error:  # 相机打开失败/断线：按重连节奏重试，不影响检测运行时
                if not self.stop_event.is_set():
                    log.warning('工位 %s 独立视频推流异常：%s', self.station_id, error)
                    self.stop_event.wait(self.reconnect_s)
            finally:
                if source is not None:
                    try:
                        source.close()
                    except Exception:
                        pass
                if self.source is source:
                    self.source = None

    def _encode(self, frame):
        import cv2
        height, width = frame.shape[:2]
        if width > self.width:
            frame = cv2.resize(frame, (self.width, max(1, int(height * self.width / width))),
                               interpolation=cv2.INTER_AREA)
        ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        return buffer.tobytes() if ok else None

    def _post(self, data):
        url = f'{self.board_url}/api/edge/stations/{quote(self.station_id, safe="")}/video.jpg'
        try:
            self.poster(url, token=self.token, body=data, content_type='image/jpeg', timeout=self.timeout_s)
        except (ValueError, KeyError, OSError) as error:
            log.warning('工位 %s 独立视频推流上报失败：%s', self.station_id, error)
            self.stop_event.wait(1.0)
