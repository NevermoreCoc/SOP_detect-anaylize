"""视频流服务的运行时：按工位管理相机取流、录像、帧信箱与看板推流。

职责与位置：进程启动后由 VideoService 扫描工位配置，对相机源（rtsp/mvs/usb）各起一个
StationWorker；每个 worker 从相机取最新帧，写进 FrameHub（供检测服务长轮询取帧），
按 previewFps 把原始画面推给看板，并在工位启用录像时把同一帧交给 recorder 落盘。
检测服务启动、停止、出错都不影响这里：相机始终由本服务独占，两个进程不会抢同一个相机。
配置变化（PC 重新下发工位模板或录像参数）在下一次扫描时自动重建对应 worker。
worker 线程异常退出时把原因写进工位状态，冷却几秒后自动重建，避免“进程还在跑、推流已经停了”。
边界：不做识别、判定、轮记录与合规统计；离线录像回放不经过本服务。
"""
import json
import logging
import threading
import time
from pathlib import Path

from video import camera, frames, protocol, push, stations

log = logging.getLogger('video.service')


def signature_of(station):
    """影响取流的配置指纹：视频源、录像段与预览节奏变化时重建 worker。"""
    return json.dumps({'source': station.get('source'), 'recording': station.get('recording'),
                       'runtime': {k: stations.runtime(station).get(k)
                                   for k in ('previewFps', 'previewWidth', 'reconnectS')}},
                      sort_keys=True, ensure_ascii=False)


class StationWorker:
    """单工位视频流 worker：相机线程（camera 自带）+ 本线程取最新帧分发。"""

    def __init__(self, station, data_root, settings, board_url=None, token=None, poster=None,
                 camera_factory=None, recorder_factory=None):
        self.station_id = station['id']
        self.signature = signature_of(station)
        runtime = stations.runtime(station)
        self.fps = float(runtime['previewFps'] or 8)
        self.width = int(runtime['previewWidth'] or 960)
        self.board_url, self.token = board_url, token
        self.poster = poster or protocol.post
        self.timeout_s = float(settings['uplink']['previewTimeoutS'])
        self.hub = frames.FrameHub()
        self.stop_event = threading.Event()
        self.board_error, self.pushed, self.last_push_at = None, 0, None
        self.error = None
        self.camera = (camera_factory or camera.open_camera)(station, data_root)
        camera.attach_recorder(self.camera, station, data_root, recorder_factory=recorder_factory,
                               app_settings=settings)
        self.thread = threading.Thread(target=self._loop, name=f'video-{station["id"]}', daemon=True)
        self.thread.start()

    def _loop(self):
        """分发循环的守护壳：异常先记原因再退出，由 VideoService 按冷却时间重建 worker。"""
        try:
            self._run()
        except Exception as error:      # noqa: BLE001  线程静默死掉会让工位一直显示正常运行
            self.error = f'{type(error).__name__}: {error}'
            log.exception('工位 %s 视频流线程异常退出：%s', self.station_id, error)

    def _run(self):
        every = 1.0 / self.fps if self.fps > 0 else 0.0
        next_frame, last_push = 1, -1e9
        while not self.stop_event.is_set():
            got = self.camera.frame_at_or_after(0.0, timeout=0.5, frame_min=next_frame)
            if got is None:
                continue
            frame, t, frame_no = got
            next_frame = frame_no + 1
            wall = self.camera.wall_time(t)
            self.hub.put(frame, t, wall)
            if self.board_url is None or wall - last_push < every - 1e-6:
                continue
            last_push = wall
            data = push.encode(frame, self.width)
            if not data:
                continue
            ok = push.send(self.board_url, self.station_id, data, token=self.token, timeout=self.timeout_s,
                           poster=self.poster)
            self.pushed += 1 if ok else 0
            self.board_error = None if ok else '推流失败'
            self.last_push_at = wall

    def status(self):
        """给检测服务与看板看的状态：相机/录像状态、帧号、推流情况与线程异常原因。"""
        return {'id': self.station_id, 'signature': self.signature,
                'source': self.camera.describe(), 'frame': self.hub.state(), 'error': self.error,
                'board': {'url': self.board_url, 'pushed': self.pushed, 'error': self.board_error}}

    def stop(self):
        """停分发线程并关闭相机（相机关闭会顺带收尾录像）。"""
        self.stop_event.set()
        self.thread.join(timeout=5)
        self.camera.close()


class VideoService:
    """一个进程里所有工位的视频流管理：按配置增删 worker，对外提供帧与状态。"""

    crash_retry_s = 5.0      # worker 线程崩了以后等这么久再重建，避免必崩的配置每秒重开相机

    def __init__(self, configs, data_root, board_url=None, token=None, settings=None, poll_s=1.0,
                 camera_factory=None, recorder_factory=None, poster=None):
        self.configs, self.data_root = Path(configs), Path(data_root)
        self.board_url = board_url.rstrip('/') if board_url else None
        self.token, self.settings, self.poll_s = token, settings, poll_s
        self.camera_factory, self.recorder_factory, self.poster = camera_factory, recorder_factory, poster
        self.workers, self.errors, self.lock = {}, {}, threading.Lock()
        self.crash_at = {}
        self.stop_event, self.thread = threading.Event(), None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._supervise, name='video-service', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        with self.lock:
            workers = list(self.workers.values())
            self.workers.clear()
        for worker in workers:
            worker.stop()

    def _supervise(self):
        while not self.stop_event.is_set():
            for station_id in stations.list_ids(self.configs):
                if self.stop_event.is_set():
                    break
                try:
                    self._ensure(station_id)
                except Exception as error:      # noqa: BLE001  单工位配置/相机问题不能拖死其它工位
                    self.errors[station_id] = f'{type(error).__name__}: {error}'
                    log.warning('工位 %s 视频流启动失败：%s', station_id, error)
            self.stop_event.wait(self.poll_s)

    def _ensure(self, station_id):
        station = stations.load(station_id, self.configs)
        kind = (station.get('source') or {}).get('kind')
        if kind not in stations.CAMERA_KINDS:
            self._remove(station_id)      # 离线录像由看板与检测服务各自读文件，本服务不占相机
            self.errors.pop(station_id, None)
            return
        problems = stations.errors(station)
        if problems:
            raise ValueError('；'.join(problems))
        signature = signature_of(station)
        with self.lock:
            worker = self.workers.get(station_id)
        if worker is not None and (worker.signature != signature or not worker.thread.is_alive()):
            crashed = worker.error
            self._remove(station_id)
            worker = None
            if crashed:
                self.errors[station_id] = crashed
                self.crash_at[station_id] = time.monotonic()
                log.warning('工位 %s 视频流线程已退出，%ss 后重建：%s', station_id, self.crash_retry_s, crashed)
        if worker is None and self._cooling(station_id):
            return
        if worker is None:
            worker = StationWorker(station, self.data_root, self.settings,
                                   self.board_url, self.token, self.poster,
                                   camera_factory=self.camera_factory, recorder_factory=self.recorder_factory)
            with self.lock:
                self.workers[station_id] = worker
            log.info('工位 %s 视频流已启动（%s）', station_id, kind)
            self.errors.pop(station_id, None)
            self.crash_at.pop(station_id, None)

    def _cooling(self, station_id):
        """刚崩过的工位在冷却期内不重建，避免一个必崩的配置反复重开相机。"""
        crashed_at = self.crash_at.get(station_id)
        return crashed_at is not None and time.monotonic() - crashed_at < self.crash_retry_s

    def _remove(self, station_id):
        with self.lock:
            worker = self.workers.pop(station_id, None)
        self.crash_at.pop(station_id, None)
        if worker is not None:
            worker.stop()
            log.info('工位 %s 视频流已停止', station_id)

    def worker(self, station_id):
        """取工位 worker；工位不存在或不是相机源时抛 KeyError / ValueError。"""
        with self.lock:
            worker = self.workers.get(station_id)
        if worker is None:
            stations.load(station_id, self.configs)     # 不存在抛 KeyError
            raise ValueError(f'工位 {station_id} 不是相机视频源，或视频流尚未就绪')
        return worker

    def status(self, station_id):
        """单工位状态：worker 未就绪时也给一份可读的状态与错误原因。"""
        with self.lock:
            worker = self.workers.get(station_id)
        if worker is not None:
            return worker.status()
        station = stations.load(station_id, self.configs)
        kind = (station.get('source') or {}).get('kind')
        return {'id': station_id, 'source': {'kind': kind, 'state': 'disabled' if kind not in stations.CAMERA_KINDS
                                                                        else 'starting'},
                'frame': {'frame': 0, 'timeS': None, 'wall': None},
                'error': self.errors.get(station_id),
                'board': {'url': self.board_url}}

    def statuses(self):
        """所有工位状态。"""
        return [self.status(station_id) for station_id in stations.list_ids(self.configs)]
