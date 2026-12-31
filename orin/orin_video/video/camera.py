"""视频流服务的相机取流层：海康 RTSP、海康 USB3 Vision（MVS SDK）与 USB（UVC）摄像头。

职责与位置：一个工位一条守护线程，循环“打开 → 连续读帧 → 掉线按 reconnectS 重开”，
每帧写入 LatestFrame，同时交给录像器入队。上层 VideoService 从这里取最新帧做推送与帧服务。
Jetson（AGX Orin）上 RTSP 用 GStreamer 硬件解码（nvv4l2decoder），其它机器走 OpenCV 的 FFmpeg；
USB3 Vision 工业相机走海康 MVS SDK（见 mvs_camera.py），UVC 摄像头走 Linux 的 V4L2。
离线录像由看板本机播放，检测服务直接读文件，不经过本服务。
边界：只取帧与时序，不做识别、不做判定、不碰业务阈值。
"""
import logging
import os
import platform
import threading
import time
from pathlib import Path

import cv2

from video import stations

log = logging.getLogger('video.camera')

CODECS = {'h264': ('rtph264depay', 'h264parse'), 'h265': ('rtph265depay', 'h265parse')}
WARN_REPEAT_S = 60.0


def is_jetson():
    """是不是 Jetson 设备（aarch64 且存在 /etc/nv_tegra_release）。"""
    return platform.machine() == 'aarch64' and Path('/etc/nv_tegra_release').exists()


def has_gstreamer():
    """这台机器装的 OpenCV 是否带 GStreamer 支持（查 getBuildInformation 里的那一行）。"""
    info = cv2.getBuildInformation()
    line = next((x for x in info.splitlines() if 'GStreamer' in x), '')
    return 'YES' in line


def gst_pipeline(url, codec='h264', latency_ms=200, transport='tcp', hardware=True):
    """拼一条 RTSP → BGR 的 GStreamer 流水线字符串给 OpenCV 用（只保留最新帧）。"""
    if codec not in CODECS:
        raise ValueError(f'codec 必须是 {tuple(CODECS)} 之一')
    depay, parse = CODECS[codec]
    decode = 'nvv4l2decoder ! nvvidconv ! video/x-raw,format=BGRx' if hardware else 'avdec_' + codec + ' ! videoconvert'
    return (f'rtspsrc location="{url}" latency={int(latency_ms)} protocols={transport} ! {depay} ! {parse} ! '
            f'{decode} ! videoconvert ! video/x-raw,format=BGR ! appsink drop=true max-buffers=1 sync=false')


def choose_decoder(source, gstreamer, jetson):
    """决定这路相机用哪种解码：配置写死就用配置的，auto 时按机器能力挑。"""
    wanted = source.get('decoder', 'auto')
    if wanted != 'auto':
        if wanted.startswith('gstreamer') and not gstreamer:
            raise ValueError('这台机器的 OpenCV 没有 GStreamer 支持，不能用 decoder=' + wanted)
        return wanted
    if gstreamer and jetson:
        return 'gstreamer-nv'
    return 'ffmpeg'


def open_rtsp(url, source):
    """按配置与本机能力打开相机，返回 (OpenCV VideoCapture, 实际用的解码器名)。"""
    decoder = choose_decoder(source, has_gstreamer(), is_jetson())
    transport = source.get('transport', 'tcp')
    if decoder.startswith('gstreamer'):
        pipeline = gst_pipeline(url, source.get('codec', 'h264'), source.get('latencyMs', 200), transport,
                                hardware=decoder == 'gstreamer-nv')
        return cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER), decoder
    os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = f'rtsp_transport;{transport}'
    return cv2.VideoCapture(url, cv2.CAP_FFMPEG), decoder


def open_usb(source):
    """打开 USB 摄像头（UVC 免驱），返回 (OpenCV VideoCapture, 'v4l2')。"""
    cap = cv2.VideoCapture(source['device'], cv2.CAP_V4L2)
    if not cap.isOpened():
        return cap, 'v4l2'
    if source.get('fourcc'):
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*source['fourcc']))
    for key, prop in (('width', cv2.CAP_PROP_FRAME_WIDTH), ('height', cv2.CAP_PROP_FRAME_HEIGHT),
                      ('fps', cv2.CAP_PROP_FPS)):
        if source.get(key):
            cap.set(prop, source[key])
    return cap, 'v4l2'


def open_mvs(source):
    """打开海康 USB3 Vision 工业相机（MVS SDK），返回 (MvsCamera, 'mvs')。"""
    from video.mvs_camera import MvsCamera
    return MvsCamera(source), 'mvs'


class LatestFrame:
    """取流线程与消费者之间的“最新一帧”信箱：只留最新，读慢自动跳过中间帧。"""

    def __init__(self):
        self.cond = threading.Condition()
        self.frame, self.t, self.seq = None, None, 0
        self.frame_no = None

    def put(self, frame, t, frame_no):
        """写入最新一帧并唤醒所有等待者；覆盖式写入，旧的帧直接丢掉。"""
        with self.cond:
            self.frame, self.t, self.seq = frame, t, self.seq + 1
            self.frame_no = frame_no
            self.cond.notify_all()

    def at_or_after(self, t_min, timeout, frame_min=None):
        """等一帧：流时间不早于 t_min（且帧号不小于 frame_min）时返回，超时返回 None。"""
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.t is None or self.t < t_min - 1e-6 or \
                    (frame_min is not None and (self.frame_no is None or self.frame_no < frame_min)):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)
            return (self.frame, self.t, self.frame_no) if frame_min is not None else (self.frame, self.t)


class CameraSource:
    """相机实时源的公共骨架：一条 daemon 取流线程把最新帧写进 LatestFrame，并交给录像器入队。

    线程模型：构造时就起线程（名字 <kind>-<工位>），循环“打开 → 连续 read → 失败就等
    reconnectS 再重开”。时间基准：流时间是 clock() - t0，wall_time 换算回墙上时间。
    """

    kind = 'camera'
    open_error = '无法打开相机视频流'

    def __init__(self, station, opener, clock=time.monotonic, wall=time.time):
        self.station, self.source = station, station['source']
        self.opener, self.clock = opener, clock
        self.reconnect_s = stations.runtime(station)['reconnectS']
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        self.t0, self.wall0 = clock(), wall()
        self.state, self.error, self.decoder, self.size, self.frames = 'connecting', None, None, None, 0
        self.recorder, self.recording_error = None, None   # 工位启用录像时由 attach_recorder 挂上
        self.warn_repeat_s = WARN_REPEAT_S
        self._disconnected, self._last_warn_at, self._last_warn_error = False, -1e9, None
        self.last_progress = self.clock()
        self.thread = threading.Thread(target=self.loop, name=f'{self.kind}-{station["id"]}', daemon=True)
        self.thread.start()

    def _log_disconnected(self, error):
        """相机断连或重连失败时记 warning：状态变化或错误变化立刻记，同类持续断连按限频记。"""
        now = self.clock()
        if not self._disconnected or error != self._last_warn_error or (now - self._last_warn_at >= self.warn_repeat_s):
            log.warning('工位 %s 相机(%s)断开/重连中：%s', self.station['id'], self.kind, error)
            self._last_warn_at = now
            self._last_warn_error = error
        self._disconnected = True

    def _log_restored(self):
        """此前处于断开状态时，恢复取流记一条 info。"""
        if self._disconnected:
            log.info('工位 %s 相机(%s)取流恢复正常（解码：%s）', self.station['id'], self.kind, self.decoder)
            self._disconnected = False
            self._last_warn_error = None

    def loop(self):
        """取流线程主体：读帧 → 写 LatestFrame + 录像入队；失败退到重连节奏，不抛异常退出。

        打开相机可能直接抛异常（缺 MVS SDK、设备被占用、解码器不可用），这类错误同样按
        重连处理并写进状态：服务不能因为一路相机打不开就整个 worker 静默死掉。
        """
        while not self.stop_event.is_set():
            self.last_progress = self.clock()
            try:
                cap, self.decoder = self.opener()
            except Exception as error:      # noqa: BLE001  相机/SDK 抛什么都要落到状态里
                self.state, self.error = 'reconnecting', f'{type(error).__name__}: {error}'
                self._log_disconnected(self.error)
                self.last_progress = self.clock()
                self.stop_event.wait(self.reconnect_s)
                self.last_progress = self.clock()
                continue
            if not cap.isOpened():
                self.state = 'reconnecting'
                self.error = getattr(cap, 'error', None) or self.open_error
                self._log_disconnected(self.error)
                self.last_progress = self.clock()
                self.stop_event.wait(self.reconnect_s)
                self.last_progress = self.clock()
                continue
            self.state, self.error = 'streaming', None
            self._log_restored()
            try:
                while not self.stop_event.is_set():
                    ok, frame = cap.read()
                    self.last_progress = self.clock()
                    if not ok:
                        if getattr(cap, 'recoverable', False):
                            continue        # 暂时没新帧：句柄还在，继续等
                        self.state, self.error = 'reconnecting', getattr(cap, 'error', None) or '视频流中断'
                        self._log_disconnected(self.error)
                        break
                    self.size = (frame.shape[1], frame.shape[0])
                    self.frames += 1
                    t = self.clock() - self.t0
                    self.latest.put(frame, t, self.frames)
                    recorder = self.recorder
                    if recorder is not None:
                        recorder.offer(frame, self.wall_time(t))   # 只入队，编码在录像线程里做
            finally:
                cap.release()
            self.last_progress = self.clock()
            self.stop_event.wait(self.reconnect_s)
            self.last_progress = self.clock()

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        """等 t_min 之后（且帧号满足 frame_min）的最新一帧；超时返回 None。"""
        return self.latest.at_or_after(t_min, timeout, frame_min)

    def wall_time(self, t):
        """把流时间换算成墙上时间（秒级浮点）。"""
        return self.wall0 + t

    def close(self):
        """停取流线程，最多等 5 秒；相机句柄由线程里的 finally 释放，挂了录像就再收尾录像。"""
        self.stop_event.set()
        self.thread.join(timeout=5)
        if self.recorder is not None:
            self.recorder.close()

    def recording(self):
        """录像状态（给状态接口用）；没启用录像时为 None。"""
        if self.recorder is not None:
            return self.recorder.status()
        return {'state': 'error', 'error': self.recording_error} if self.recording_error else None


class RtspSource(CameraSource):
    """海康网络相机的实时源；地址模板里的凭据由 stations.stream_url 换成真实账号。"""

    kind = 'rtsp'

    def __init__(self, station, data_root, opener=open_rtsp, clock=time.monotonic, wall=time.time):
        self.url = stations.stream_url(station, data_root)
        super().__init__(station, lambda: opener(self.url, station['source']), clock=clock, wall=wall)

    def describe(self):
        """给状态接口看的源描述：类型、地址模板（不含凭据）、解码器、状态、帧数。"""
        return {'kind': 'rtsp', 'url': self.source['url'], 'decoder': self.decoder, 'state': self.state,
                'error': self.error, 'size': self.size, 'frames': self.frames, 'recording': self.recording()}


class UsbSource(CameraSource):
    """USB（UVC）摄像头的实时源，走 V4L2 打开。"""

    kind = 'usb'
    open_error = '无法打开 USB 摄像头'

    def __init__(self, station, opener=open_usb, clock=time.monotonic, wall=time.time):
        super().__init__(station, lambda: opener(station['source']), clock=clock, wall=wall)

    def describe(self):
        """给状态接口看的源描述：类型、设备、解码方式、状态、实际尺寸与帧数。"""
        return {'kind': 'usb', 'device': self.source.get('device'), 'decoder': self.decoder,
                'state': self.state, 'error': self.error, 'size': self.size, 'frames': self.frames,
                'recording': self.recording()}


class MvsSource(CameraSource):
    """海康 USB3 Vision 工业相机的实时源（MVS SDK），像素格式固定 BGR8。"""

    kind = 'mvs'
    open_error = '无法打开 MVS 相机（USB3 Vision）'

    def __init__(self, station, opener=open_mvs, clock=time.monotonic, wall=time.time):
        super().__init__(station, lambda: opener(station['source']), clock=clock, wall=wall)

    def describe(self):
        """给状态接口看的源描述：类型、序列号、解码方式、状态、实际尺寸与帧数。"""
        return {'kind': 'mvs', 'serial': self.source.get('serial'), 'decoder': self.decoder,
                'state': self.state, 'error': self.error, 'size': self.size, 'frames': self.frames,
                'recording': self.recording()}


def open_camera(station, data_root):
    """按工位配置打开实时相机源；kind 不是相机时抛 ValueError。"""
    kind = (station.get('source') or {}).get('kind')
    if kind == 'rtsp':
        return RtspSource(station, data_root)
    if kind == 'usb':
        return UsbSource(station)
    if kind == 'mvs':
        return MvsSource(station)
    raise ValueError(f'不是相机视频源：{kind}')


def attach_recorder(camera, station, data_root, recorder_factory=None, app_settings=None):
    """工位启用了录像（recording.enabled）就给实时相机源挂一个录像器，返回它；没启用返回 None。

    recorder_factory / app_settings 供测试注入。
    """
    from video import recorder
    config = recorder.recording_settings(station)
    if config is None:
        return None
    rec_cfg = (app_settings or recorder.SETTINGS)['recording']
    folder = recorder.recording_folder(station, data_root, root=rec_cfg.get('dir') if app_settings else None)
    try:
        if recorder_factory is not None:
            camera.recorder = recorder_factory(station['id'], config, folder).start()
        else:
            camera.recorder = recorder.Recorder(
                station['id'], config, folder,
                require_mount=rec_cfg.get('requireMount') or None,
                min_free_percent=rec_cfg.get('minFreePercent'),
            ).start()
    except OSError as error:      # 录像盘未挂载或不可写只影响录像：推流与识别照常，原因显示在状态里
        camera.recording_error = f'录像目录不可用：{error}'
        log.warning('工位 %s 录像未启动：%s', station['id'], error)
        return None
    return camera.recorder
