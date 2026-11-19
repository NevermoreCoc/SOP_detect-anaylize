"""Video sources for the live runtime: a Hikvision RTSP camera, or a registered recording replayed as a camera.

Both hand out "the newest frame at or after time t" with a stream clock in
seconds, so a slow consumer drops frames instead of falling behind — what a
real camera does. RTSP on a Jetson (AGX Orin) decodes with GStreamer and the
hardware decoder (nvv4l2decoder); elsewhere OpenCV's FFmpeg backend is used.
A camera that drops out is reopened every `reconnectS` seconds.

Hikvision paths: /Streaming/Channels/101 is camera 1 main stream, 102 its sub stream.
"""
import os
import platform
import threading
import time
from pathlib import Path

import cv2

from prototype_sop.board import stations

CODECS = {'h264': ('rtph264depay', 'h264parse'), 'h265': ('rtph265depay', 'h265parse')}


def is_jetson():
    return platform.machine() == 'aarch64' and Path('/etc/nv_tegra_release').exists()


def has_gstreamer():
    info = cv2.getBuildInformation()
    line = next((x for x in info.splitlines() if 'GStreamer' in x), '')
    return 'YES' in line


def gst_pipeline(url, codec='h264', latency_ms=200, transport='tcp', hardware=True):
    """GStreamer pipeline from an RTSP url to BGR frames for OpenCV; newest frame only."""
    if codec not in CODECS:
        raise ValueError(f'codec 必须是 {tuple(CODECS)} 之一')
    depay, parse = CODECS[codec]
    decode = 'nvv4l2decoder ! nvvidconv ! video/x-raw,format=BGRx' if hardware else 'avdec_' + codec + ' ! videoconvert'
    return (f'rtspsrc location="{url}" latency={int(latency_ms)} protocols={transport} ! {depay} ! {parse} ! '
            f'{decode} ! videoconvert ! video/x-raw,format=BGR ! appsink drop=true max-buffers=1 sync=false')


def choose_decoder(source, gstreamer, jetson):
    wanted = source.get('decoder', 'auto')
    if wanted != 'auto':
        if wanted.startswith('gstreamer') and not gstreamer:
            raise ValueError('这台机器的 OpenCV 没有 GStreamer 支持，不能用 decoder=' + wanted)
        return wanted
    if gstreamer and jetson:
        return 'gstreamer-nv'
    return 'ffmpeg'


def open_rtsp(url, source):
    """An OpenCV capture for the camera, with the decoder the config and machine allow."""
    decoder = choose_decoder(source, has_gstreamer(), is_jetson())
    transport = source.get('transport', 'tcp')
    if decoder.startswith('gstreamer'):
        pipeline = gst_pipeline(url, source.get('codec', 'h264'), source.get('latencyMs', 200), transport,
                                hardware=decoder == 'gstreamer-nv')
        return cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER), decoder
    os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = f'rtsp_transport;{transport}'
    return cv2.VideoCapture(url, cv2.CAP_FFMPEG), decoder


class LatestFrame:
    """The newest (frame, stream time) handed between a reader thread and the runtime."""

    def __init__(self):
        self.cond = threading.Condition()
        self.frame, self.t, self.seq = None, None, 0

    def put(self, frame, t):
        with self.cond:
            self.frame, self.t, self.seq = frame, t, self.seq + 1
            self.cond.notify_all()

    def at_or_after(self, t_min, timeout):
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.t is None or self.t < t_min - 1e-6:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)
            return self.frame, self.t


class RtspSource:
    kind = 'rtsp'

    def __init__(self, station, data_root, opener=open_rtsp, clock=time.monotonic, wall=time.time):
        self.station, self.source = station, station['source']
        self.url = stations.stream_url(station, data_root)
        self.opener, self.clock = opener, clock
        self.reconnect_s = stations.runtime(station)['reconnectS']
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        self.t0, self.wall0 = clock(), wall()
        self.state, self.error, self.decoder, self.size, self.frames = 'connecting', None, None, None, 0
        self.thread = threading.Thread(target=self.loop, name=f'rtsp-{station["id"]}', daemon=True)
        self.thread.start()

    def describe(self):
        """Where the frames come from, without credentials."""
        return {'kind': 'rtsp', 'url': self.source['url'], 'decoder': self.decoder, 'state': self.state,
                'error': self.error, 'size': self.size, 'frames': self.frames}

    def loop(self):
        while not self.stop_event.is_set():
            cap, self.decoder = self.opener(self.url, self.source)
            if not cap.isOpened():
                self.state, self.error = 'reconnecting', '无法打开相机视频流'
                self.stop_event.wait(self.reconnect_s)
                continue
            self.state, self.error = 'streaming', None
            try:
                while not self.stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        self.state, self.error = 'reconnecting', '视频流中断'
                        break
                    self.size = (frame.shape[1], frame.shape[0])
                    self.frames += 1
                    self.latest.put(frame, self.clock() - self.t0)
            finally:
                cap.release()
            self.stop_event.wait(self.reconnect_s)

    def frame_at_or_after(self, t_min, timeout=1.0):
        return self.latest.at_or_after(t_min, timeout)

    def wall_time(self, t):
        return self.wall0 + t

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=5)


class FileSource:
    """A registered recording played as a camera: at real speed (frames dropped when the consumer is slow) or,
    with realtime=False, frame-exact as fast as the consumer reads. Loops add the clip length to the clock."""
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
        cap = cv2.VideoCapture(self.path)
        if not cap.isOpened():
            raise ValueError(f'无法打开录像 {self.path}')
        return cap

    def describe(self):
        return {'kind': 'file', 'path': Path(self.path).name, 'window': [self.start_s, self.end_s],
                'loops': self.loops, 'state': self.state, 'error': self.error, 'size': self.size,
                'frames': self.frames, 'realtime': self.realtime}

    def next_frame(self, decode=True):
        """(frame or None, stream time) of the next frame in the window; (None, None) at the end without looping."""
        while True:
            if not self.cap.grab():
                video_t = None
            else:
                video_t = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if video_t is None or video_t >= self.end_s:
                if not self.loop_video:
                    self.state = 'ended'
                    return None, None
                # Sequential reading only: seeking an HEVC recording returns wrong frames, so reopen.
                self.cap.release()
                self.cap = self._open()
                self.loops += 1
                continue
            if video_t < self.start_s - 1e-6:
                continue
            stream_t = self.loops * (self.end_s - self.start_s) + video_t - self.start_s
            if not decode:
                return None, stream_t
            ok, frame = self.cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            self.frames += 1
            return frame, stream_t

    def pump(self):
        while not self.stop_event.is_set():
            _, t = self.next_frame(decode=False)
            if t is None:
                return
            delay = t - (self.clock() - self.t0)
            if delay < -0.2:
                continue   # behind real time: skip decoding this frame, as a camera would drop it
            if delay > 0:
                self.stop_event.wait(delay)
            ok, frame = self.cap.retrieve()
            if ok:
                self.frames += 1
                self.latest.put(frame, t)

    def frame_at_or_after(self, t_min, timeout=1.0):
        if self.realtime:
            return self.latest.at_or_after(t_min, timeout)
        while True:
            frame, t = self.next_frame(decode=False)
            if t is None:
                return None
            if t >= t_min - 1e-6:
                ok, frame = self.cap.retrieve()
                if not ok:
                    raise ValueError('读帧失败')
                self.frames += 1
                return frame, t

    def wall_time(self, t):
        return self.wall0 + t

    def close(self):
        self.stop_event.set()
        if self.realtime:
            self.thread.join(timeout=5)
        self.cap.release()


def open_source(station, data_root, registry, root, realtime=True):
    """The station's configured source."""
    from video_registry import find, video_file
    source = station['source']
    if source['kind'] == 'rtsp':
        return RtspSource(station, data_root)
    entry = find(source['video'], registry)
    return FileSource(video_file(entry, root), source.get('startS', 0.0), source.get('endS'),
                      source.get('loop', True), realtime)
