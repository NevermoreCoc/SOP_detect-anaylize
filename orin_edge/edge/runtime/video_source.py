"""实时运行时的视频源：海康 RTSP 相机、海康 USB3 Vision 工业相机（MVS SDK）、USB（UVC）摄像头，
或把已登记的录像当相机回放。

职责与位置：供 edge/runtime/live.py 的采样判定线程与预览线程取帧，是整条链路的入口。
对外都是“给出流时间 t 处或之后的最新一帧”（流时间以秒计），所以消费慢就丢帧而不是
越追越落后——和真实相机一致，判定看到的是当下画面，不是历史积压。
Jetson（AGX Orin）上 RTSP 用 GStreamer 硬件解码（nvv4l2decoder），其它机器走 OpenCV 的 FFmpeg；
USB3 Vision 工业相机走海康 MVS SDK（见 mvs_camera.py），UVC 摄像头走 Linux 的 V4L2。
相机掉线后每 reconnectS 秒重连，状态变化由 live.py 转成 camera_lost / camera_restored 事件。
边界：这里只管取帧与时序，不做识别、不做判定，也不碰业务阈值。
海康地址：/Streaming/Channels/101 是 1 号相机主码流，102 是它的子码流。
"""
import os
import platform
import threading
import time
from pathlib import Path

import cv2

from edge.station import stations

CODECS = {'h264': ('rtph264depay', 'h264parse'), 'h265': ('rtph265depay', 'h265parse')}


def is_jetson():
    """是不是 Jetson 设备（aarch64 且存在 /etc/nv_tegra_release）；决定能不能用硬件解码。"""
    return platform.machine() == 'aarch64' and Path('/etc/nv_tegra_release').exists()


def has_gstreamer():
    """这台机器装的 OpenCV 是否带 GStreamer 支持（查 getBuildInformation 里的那一行）。

    没有它就只能用 FFmpeg 软解，硬解流水线一启动就会失败。
    """
    info = cv2.getBuildInformation()
    line = next((x for x in info.splitlines() if 'GStreamer' in x), '')
    return 'YES' in line


def gst_pipeline(url, codec='h264', latency_ms=200, transport='tcp', hardware=True):
    """拼一条 RTSP → BGR 的 GStreamer 流水线字符串给 OpenCV 用（只保留最新帧）。

    参数：url 带凭据的 RTSP 地址；codec 'h264' 或 'h265'；latency_ms 抖动缓冲；
    transport 'tcp' 或 'udp'；hardware True 用 nvv4l2decoder 硬解，False 用 avdec 软解。
    返回：流水线字符串。
    异常：codec 不在支持列表里时抛 ValueError（传错的编码不会静默走默认值）。
    末尾 appsink 的 drop=true、max-buffers=1 是“只看最新帧”的关键，慢一点就丢旧帧。
    """
    if codec not in CODECS:
        raise ValueError(f'codec 必须是 {tuple(CODECS)} 之一')
    depay, parse = CODECS[codec]
    decode = 'nvv4l2decoder ! nvvidconv ! video/x-raw,format=BGRx' if hardware else 'avdec_' + codec + ' ! videoconvert'
    return (f'rtspsrc location="{url}" latency={int(latency_ms)} protocols={transport} ! {depay} ! {parse} ! '
            f'{decode} ! videoconvert ! video/x-raw,format=BGR ! appsink drop=true max-buffers=1 sync=false')


def choose_decoder(source, gstreamer, jetson):
    """决定这路相机用哪种解码：配置写死就用配置的，auto 时按机器能力挑。

    参数：source 工位视频源配置（看 decoder）；gstreamer 本机 OpenCV 是否有 GStreamer；
    jetson 是否 Jetson 设备。返回 'gstreamer-nv' / 'gstreamer' / 'ffmpeg' 之一。
    异常：配置指定了 GStreamer 解码但本机 OpenCV 不支持时抛 ValueError——宁可起不来，
    也不要悄悄换成软解让人以为在用硬解。
    """
    wanted = source.get('decoder', 'auto')
    if wanted != 'auto':
        if wanted.startswith('gstreamer') and not gstreamer:
            raise ValueError('这台机器的 OpenCV 没有 GStreamer 支持，不能用 decoder=' + wanted)
        return wanted
    if gstreamer and jetson:
        return 'gstreamer-nv'
    return 'ffmpeg'


def open_rtsp(url, source):
    """按配置与本机能力打开相机，返回 (OpenCV VideoCapture, 实际用的解码器名)。

    参数：url 带凭据的 RTSP 地址；source 工位视频源配置（decoder、codec、latencyMs、transport）。
    FFmpeg 分支通过环境变量 OPENCV_FFMPEG_CAPTURE_OPTIONS 传 rtsp_transport，因为
    VideoCapture 没有直接给传输协议的参数；这是 OpenCV 的既有约定。
    """
    decoder = choose_decoder(source, has_gstreamer(), is_jetson())
    transport = source.get('transport', 'tcp')
    if decoder.startswith('gstreamer'):
        pipeline = gst_pipeline(url, source.get('codec', 'h264'), source.get('latencyMs', 200), transport,
                                hardware=decoder == 'gstreamer-nv')
        return cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER), decoder
    os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = f'rtsp_transport;{transport}'
    return cv2.VideoCapture(url, cv2.CAP_FFMPEG), decoder


def open_usb(source):
    """打开 USB 摄像头（UVC 免驱），返回 (OpenCV VideoCapture, 'v4l2')。

    参数：source 工位视频源配置，device 是摄像头序号或 /dev/videoN；可选 width、height、
    fps、fourcc（如 MJPG）。分辨率和帧率是相机能力，只在配置里给了才设置，没给就用相机
    默认格式——不替用户猜一个分辨率。1080p 高帧率 UVC 相机通常只在 MJPG 下给得出来，
    这类相机在配置里写 "fourcc": "MJPG"。
    走 V4L2 后端（Jetson 与普通 Linux 都可用）；打不开时返回的句柄 isOpened() 为 False，
    由取流线程按重连节奏重试，不在这里抛异常。
    """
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
    """打开海康 USB3 Vision 工业相机（MVS SDK），返回 (MvsCamera, 'mvs')。

    参数：source 工位视频源配置（serial 可选，width/height、exposureUs、gain、fps 可选）。
    相机句柄的打开细节在 edge/runtime/mvs_camera.py；这里只在用到时才导入 SDK，
    非 MVS 工位不加载 vendor 模块与它的动态库。
    打不开时返回的句柄 isOpened() 为 False，原因在 error 里，由取流线程按重连节奏重试。
    """
    from edge.runtime.mvs_camera import MvsCamera
    return MvsCamera(source), 'mvs'


class LatestFrame:
    """取流线程与消费者之间的“最新一帧”信箱：只留最新，读慢自动跳过中间帧。

    用条件变量而不是队列：队列会积压（越跑越延迟），信箱只保证“拿到的是当前画面”。
    seq 每次写入加一，frame_no 是源侧的帧号，用来让消费者按帧号推进而不重复消费同一帧。
    """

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
        """等一帧：流时间不早于 t_min（且给了 frame_min 时帧号不小于它），超时返回 None。

        参数：t_min 最小流时间（秒）；timeout 最长等待秒数；frame_min 最小帧号，给了就
        返回 (frame, t, frame_no)，没给返回 (frame, t)。超时不抛异常，调用方据此判断
        “这一拍没新帧”，这是正常情况不是错误。
        """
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
    """相机实时源的公共骨架：一条 daemon 取流线程把最新帧写进 LatestFrame。

    线程模型：构造时就起线程（名字 <kind>-<工位>），循环“打开 → 连续 read → 失败就等
    reconnectS 再重开”，所以掉线不会让运行时线程出错，只会让 state 变成 reconnecting
    （live.py 据此发 camera_lost 事件）。
    时间基准：流时间是 clock() - t0，从本进程开始取流起算；wall_time 把流时间换算回墙上时间。
    参数：station 工位配置；opener 无参函数，返回 (VideoCapture, 解码器名)；clock 单调时钟；
    wall 墙上时钟。子类给出 kind、open_error、opener 与 describe。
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
        self.thread = threading.Thread(target=self.loop, name=f'{self.kind}-{station["id"]}', daemon=True)
        self.thread.start()

    def loop(self):
        """取流线程主体：读帧 → 写 LatestFrame；打开失败或读失败都退到重连节奏，不抛异常退出。

        read() 返回 False 时区分两种情况：recoverable 表示“暂时没新帧”（MVS 等超时），保留
        句柄继续等；其余按流中断处理，释放句柄后按 reconnectS 重开。
        打开失败时优先显示打开函数给出的具体原因（如 MVS 没发现相机、缺少序列号）。
        """
        while not self.stop_event.is_set():
            cap, self.decoder = self.opener()
            if not cap.isOpened():
                self.state = 'reconnecting'
                self.error = getattr(cap, 'error', None) or self.open_error
                self.stop_event.wait(self.reconnect_s)
                continue
            self.state, self.error = 'streaming', None
            try:
                while not self.stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        if getattr(cap, 'recoverable', False):
                            continue        # 暂时没新帧：句柄还在，继续等
                        self.state, self.error = 'reconnecting', getattr(cap, 'error', None) or '视频流中断'
                        break
                    self.size = (frame.shape[1], frame.shape[0])
                    self.frames += 1
                    # 流时间用单调时钟差值，避免系统时间被校时后时间轴回退
                    t = self.clock() - self.t0
                    self.latest.put(frame, t, self.frames)
                    recorder = self.recorder
                    if recorder is not None:
                        recorder.offer(frame, self.wall_time(t))   # 只入队，编码在录像线程里做
            finally:
                cap.release()
            self.stop_event.wait(self.reconnect_s)

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        """等 t_min 之后（且帧号满足 frame_min）的最新一帧；超时返回 None。语义同 LatestFrame。"""
        return self.latest.at_or_after(t_min, timeout, frame_min)

    def wall_time(self, t):
        """把流时间换算成墙上时间（秒级浮点），轮记录用它写 startedAt。"""
        return self.wall0 + t

    def close(self):
        """停取流线程，最多等 5 秒；相机句柄由线程里的 finally 释放。挂了录像就再收尾录像。"""
        self.stop_event.set()
        self.thread.join(timeout=5)
        if self.recorder is not None:
            self.recorder.close()

    def recording(self):
        """录像状态（给 describe 用）；没启用录像时为 None。"""
        if self.recorder is not None:
            return self.recorder.status()
        return {'state': 'error', 'error': self.recording_error} if self.recording_error else None


class RtspSource(CameraSource):
    """海康网络相机的实时源；地址模板里的凭据由 stations.stream_url 换成真实账号。

    参数：station 工位配置；data_root 取相机凭据的目录；opener 打开函数（可注入测试）；
    clock 单调时钟；wall 墙上时钟。异常：缺相机账号时由 stations.stream_url 抛 ValueError。
    """
    kind = 'rtsp'

    def __init__(self, station, data_root, opener=open_rtsp, clock=time.monotonic, wall=time.time):
        self.url = stations.stream_url(station, data_root)
        super().__init__(station, lambda: opener(self.url, station['source']), clock=clock, wall=wall)

    def describe(self):
        """给状态接口看的源描述：类型、配置里的地址模板（不含凭据）、实际解码器、状态、帧数。"""
        return {'kind': 'rtsp', 'url': self.source['url'], 'decoder': self.decoder, 'state': self.state,
                'error': self.error, 'size': self.size, 'frames': self.frames, 'recording': self.recording()}


class UsbSource(CameraSource):
    """USB（UVC）摄像头的实时源，走 V4L2 打开；带配置里的分辨率/帧率/像素格式。

    参数：station 工位配置；opener 打开函数（可注入测试）；clock 单调时钟；wall 墙上时钟。
    """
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
    """海康 USB3 Vision 工业相机的实时源（MVS SDK），像素格式固定 BGR8。

    参数：station 工位配置；opener 打开函数（可注入测试）；clock 单调时钟；wall 墙上时钟。
    """
    kind = 'mvs'
    open_error = '无法打开 MVS 相机（USB3 Vision）'

    def __init__(self, station, opener=open_mvs, clock=time.monotonic, wall=time.time):
        super().__init__(station, lambda: opener(station['source']), clock=clock, wall=wall)

    def describe(self):
        """给状态接口看的源描述：类型、序列号、解码方式、状态、实际尺寸与帧数。"""
        return {'kind': 'mvs', 'serial': self.source.get('serial'), 'decoder': self.decoder,
                'state': self.state, 'error': self.error, 'size': self.size, 'frames': self.frames,
                'recording': self.recording()}


class FileSource:
    """把登记过的录像当相机回放：realtime=True 按真实速度播（慢就丢帧），False 则逐帧全解。

    realtime=False 用于离线校验：解码到每一帧，不按时间丢帧，结论可复现。
    循环播放时流时间按圈数叠加（每圈加上片长），所以轮与轮之间不会时间倒流。
    参数：path 录像文件；start_s/end_s 回放窗口（秒）；loop 是否循环；realtime 是否按实时速度；
    wall 墙上时钟；clock 单调时钟。异常：打不开文件、窗口结束不晚于开始时抛 ValueError。
    """
    kind = 'file'

    def __init__(self, path, start_s=0.0, end_s=None, loop=True, realtime=True, wall=time.time, clock=time.monotonic):
        self.path, self.start_s, self.end_s, self.loop_video = str(path), float(start_s), end_s, loop
        self.realtime, self.clock = realtime, clock
        self.cap = self._open()
        fps, count = self.cap.get(cv2.CAP_PROP_FPS), self.cap.get(cv2.CAP_PROP_FRAME_COUNT)
        self.duration = count / fps if fps else 0.0
        self.end_s = min(float(end_s), self.duration) if end_s is not None else self.duration
        if self.end_s <= self.start_s:
            raise ValueError('录像回放的结束时间必须晚于开始时间')
        self.size = (int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        self.loops, self.frames, self.state, self.error = 0, 0, 'streaming', None
        self.wall0, self.t0 = wall(), clock()
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        if realtime:
            self.thread = threading.Thread(target=self.pump, name='file-replay', daemon=True)
            self.thread.start()

    def _open(self):
        """打开录像文件；打不开直接抛 ValueError，不返回半可用的句柄。"""
        cap = cv2.VideoCapture(self.path)
        if not cap.isOpened():
            raise ValueError(f'无法打开录像 {self.path}')
        return cap

    def describe(self):
        """给状态接口看的源描述：文件基名、回放窗口、已播圈数、状态、尺寸与帧数。"""
        return {'kind': 'file', 'path': Path(self.path).name, 'window': [self.start_s, self.end_s],
                'loops': self.loops, 'state': self.state, 'error': self.error, 'size': self.size,
                'frames': self.frames, 'realtime': self.realtime}

    def next_frame(self, decode=True):
        """读窗口内的下一帧，返回 (帧 或 None, 流时间)；不循环时到结尾返回 (None, None)。

        参数：decode=False 时只 grab 不解码，返回 (None, 流时间)，用于按时间轴推进而不付解码代价。
        异常：retrieve 失败时抛 ValueError（文件损坏或被截断）。
        时间换算：流时间 = 已播圈数 × 片长 + 文件内时间 − 窗口起点，所以循环时时间连续递增。
        """
        while True:
            if not self.cap.grab():
                video_t = None
            else:
                video_t = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if video_t is None or video_t >= self.end_s:
                if not self.loop_video:
                    self.state = 'ended'
                    return None, None
                # 只能顺序读：HEVC 录像用 seek 会取到错帧，所以重开句柄从头解
                self.cap.release()
                self.cap = self._open()
                self.loops += 1
                continue
            if video_t < self.start_s - 1e-6:
                continue
            stream_t = self.loops * (self.end_s - self.start_s) + video_t - self.start_s
            self.frames += 1
            if not decode:
                return None, stream_t
            ok, frame = self.cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            return frame, stream_t

    def pump(self):
        """实时回放线程：按“流时间 vs 真实经过时间”的差决定睡多久，落后太多就直接跳过这一帧。

        落后 0.2 秒以上就不解码了，与真实相机丢帧一致——录放要模拟相机，而不是补播积压帧。
        """
        while not self.stop_event.is_set():
            _, t = self.next_frame(decode=False)
            if t is None:
                return
            delay = t - (self.clock() - self.t0)
            if delay < -0.2:
                continue   # 已经落后真实时间：跳过这一帧的解码，就像相机会丢帧
            if delay > 0:
                self.stop_event.wait(delay)
            ok, frame = self.cap.retrieve()
            if ok:
                self.latest.put(frame, t, self.frames)

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        """取 t_min 之后（帧号满足 frame_min）的一帧。

        实时模式走 LatestFrame（与相机同语义）；非实时模式在当前线程里顺序解码直到时间到达，
        不丢帧，所以同一段录像每次校验得到的帧序列完全一致。超时参数只在实时模式用。
        异常：读帧失败抛 ValueError。
        """
        if self.realtime:
            return self.latest.at_or_after(t_min, timeout, frame_min)
        while True:
            frame, t = self.next_frame(decode=False)
            if t is None:
                return None
            if t >= t_min - 1e-6 and (frame_min is None or self.frames >= frame_min):
                ok, frame = self.cap.retrieve()
                if not ok:
                    raise ValueError('读帧失败')
                return (frame, t, self.frames) if frame_min is not None else (frame, t)

    def wall_time(self, t):
        """把流时间换算成墙上时间（秒级浮点）；录像回放因此也能写出真实的记录时间。"""
        return self.wall0 + t

    def close(self):
        """停回放线程（实时模式下最多等 5 秒）并释放录像句柄。"""
        self.stop_event.set()
        if self.realtime:
            self.thread.join(timeout=5)
        self.cap.release()


def attach_recorder(camera, station, data_root, recorder_factory=None):
    """工位启用了录像（recording.enabled）就给实时相机源挂一个录像器，返回它；没启用返回 None。

    只给实时相机挂：录像回放源本身就是录像，不再重录。recorder_factory 供测试注入。
    """
    from edge.runtime import recorder
    config = recorder.recording_settings(station)
    if config is None:
        return None
    factory = recorder_factory or recorder.Recorder
    try:
        camera.recorder = factory(station['id'], config, recorder.recording_folder(station, data_root)).start()
    except OSError as error:      # 录像盘不可写只影响录像：识别照常，原因显示在状态里
        camera.recording_error = f'录像目录不可用：{error}'
        print(f'工位 {station["id"]} 录像未启动：{error}', flush=True)
        return None
    return camera.recorder


def open_source(station, data_root, registry, root, realtime=True):
    """按工位配置打开视频源：rtsp→RtspSource，mvs→MvsSource，usb→UsbSource，file→FileSource。

    实时相机源在工位启用录像时同时挂上录像器（attach_recorder）。

    参数：station 工位配置；data_root 相机凭据目录；registry 录像登记表；root 工程根（录像相对路径）；
    realtime 录像是否按实时速度回放。
    异常：录像指纹登记不存在（find）、缺相机账号、文件打不开时抛 ValueError / KeyError。
    """
    from edge.core.run.videos import find, video_file
    source = station['source']
    if source['kind'] in ('rtsp', 'mvs', 'usb'):
        camera = {'rtsp': lambda: RtspSource(station, data_root), 'mvs': lambda: MvsSource(station),
                  'usb': lambda: UsbSource(station)}[source['kind']]()
        attach_recorder(camera, station, data_root)
        return camera
    entry = find(source['video'], registry)
    return FileSource(video_file(entry, root), source.get('startS', 0.0), source.get('endS'),
                      source.get('loop', True), realtime)
