"""检测服务的视频源：从视频流服务取实时画面，或把已登记的录像当相机回放。

职责与位置：供 edge/runtime/station_runtime.py 的采样判定线程与预览线程取帧，是识别链路的入口。
相机（RTSP/MVS/USB）由视频流服务（../orin_video，端口 8781）独占：本服务不再打开相机，
只长轮询 http://127.0.0.1:8781/api/video/stations/<id>/frame.jpg 取最新一帧，识别与判定照旧。
录像文件由检测服务自己打开（看板本机播放，Orin 跟随看板进度识别），不经过视频流服务。
对外都是“给出流时间 t 处或之后的最新一帧”（流时间以秒计），所以消费慢就丢帧而不是越追越落后。
视频流服务断开时按 reconnectS 重试，状态变化由 station_runtime.py 转成 camera_lost / camera_restored 事件。
边界：这里只管取帧与时序，不做识别、不做判定，也不碰业务阈值。
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from edge.station import stations

log = logging.getLogger('edge.capture.video_source')

DEFAULT_VIDEO_URL = 'http://127.0.0.1:8781'
STATE_REFRESH_S = 2.0


def frame_url(base, station_id, after, timeout=1.0):
    """视频流服务的取帧地址：after 是上一帧帧号，timeout 是长轮询等待秒数。"""
    from urllib.parse import quote
    return (f'{base.rstrip("/")}/api/video/stations/{quote(station_id, safe="")}/frame.jpg'
            f'?after={int(after)}&timeout={float(timeout):.2f}')


def state_url(base, station_id):
    """视频流服务单工位状态地址（取录像/相机状态给看板显示）。"""
    from urllib.parse import quote
    return f'{base.rstrip("/")}/api/video/stations/{quote(station_id, safe="")}'


def fetch_frame(url, timeout=1.0, opener=urllib.request.urlopen):
    """GET 一帧：返回 (JPEG 字节, 帧号, 流时间, 墙上时间)；不通或非 200 抛 ValueError。"""
    request = urllib.request.Request(url, headers={'Accept': 'image/jpeg'})
    try:
        with opener(request, timeout=timeout + 2.0) as response:
            data = response.read()
            if response.status != 200:
                raise ValueError(f'帧接口返回 {response.status}')
            headers = response.headers
            return (data, int(headers['X-Frame-No']), float(headers['X-Frame-Time']),
                    float(headers['X-Wall-Time']))
    except urllib.error.HTTPError as error:
        raise ValueError(f'帧接口返回 {error.code}') from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError(f'视频流服务不可达：{error}') from error


def fetch_state(url, opener=urllib.request.urlopen, timeout=2.0):
    """GET 工位状态：返回视频流服务给的 JSON（含 source.state / source.recording）。"""
    request = urllib.request.Request(url, headers={'Accept': 'application/json'})
    try:
        with opener(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
        raise ValueError(f'视频流服务状态不可用：{error}') from error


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


class ServiceSource:
    """视频流服务的实时画面源：接口与相机源一致（latest / frame_at_or_after / wall_time / describe）。

    相机与录像都在视频流服务里：本类只按长轮询把最新一帧搬进 LatestFrame；取不到时进入
    reconnecting 并按 reconnectS 重试，绝不让识别线程崩掉。录像与相机状态每 2 秒拉一次，
    随 describe() 报给看板，保证“录像中”这类提示仍然可见。
    """

    kind = 'camera'
    realtime = True

    def __init__(self, station, video_url=None, opener=urllib.request.urlopen, clock=time.monotonic,
                 wall=time.time):
        self.station, self.source = station, station['source']
        self.base = (video_url or DEFAULT_VIDEO_URL).rstrip('/')
        self.opener = opener
        self.clock, self.wall = clock, wall
        self.reconnect_s = stations.runtime(station)['reconnectS']
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        self.state, self.error, self.size, self.frames = 'connecting', None, None, 0
        self.recording_state, self.service_state = None, None
        self.wall_offset, self.last_t = None, None
        self.warn_repeat_s, self._last_warn_at, self._last_warn_error = 60.0, -1e9, None
        self.last_progress = clock()
        self.thread = threading.Thread(target=self.loop, name=f'video-{station["id"]}', daemon=True)
        self.thread.start()

    def _log_reconnecting(self, error):
        """连不上视频流服务时限频记 warning：错误变化立即记，同类问题按 warn_repeat_s 限频。"""
        now = self.clock()
        if error != self._last_warn_error or now - self._last_warn_at >= self.warn_repeat_s:
            log.warning('工位 %s 取不到视频流（%s）：%s', self.station['id'], self.base, error)
            self._last_warn_at, self._last_warn_error = now, error

    def loop(self):
        """取帧线程：长轮询 → 解码 → 写 LatestFrame；失败退到重连节奏，不抛异常退出。"""
        after, last_meta = 0, -1e9
        while not self.stop_event.is_set():
            self.last_progress = self.clock()
            try:
                data, number, t, wall_at = fetch_frame(
                    frame_url(self.base, self.station['id'], after), opener=self.opener)
                frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    raise ValueError('帧数据无法解码')
                self.size = (frame.shape[1], frame.shape[0])
                self.frames += 1
                # 视频流服务重启后流时间归零：检测到明显回退就重算墙上时间偏移
                if self.wall_offset is None or (self.last_t is not None and t + 1.0 < self.last_t):
                    self.wall_offset = wall_at - t
                self.last_t = t
                self.state, self.error = 'streaming', None
                self.latest.put(frame, t, number)
                after = number
                if self.clock() - last_meta >= STATE_REFRESH_S:
                    last_meta = self.clock()
                    self._refresh_meta()
            except ValueError as error:
                self.state, self.error = 'reconnecting', str(error)
                self._log_reconnecting(str(error))
                self.last_progress = self.clock()
                self.stop_event.wait(self.reconnect_s)
                self.last_progress = self.clock()

    def _refresh_meta(self):
        """拉一次视频流服务状态：录像与相机状态失败不影响取帧，只保留上一次的值。"""
        try:
            status = fetch_state(state_url(self.base, self.station['id']), opener=self.opener)
        except ValueError:
            return
        source = status.get('source') or {}
        self.service_state = source.get('state')
        self.recording_state = source.get('recording')

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        """取 t_min 之后（帧号满足 frame_min）的最新一帧；超时返回 None。"""
        return self.latest.at_or_after(t_min, timeout, frame_min)

    def wall_time(self, t):
        """流时间换算成墙上时间：用视频流服务给的帧时间偏移，保证记录时间与对端一致。"""
        return t + (self.wall_offset if self.wall_offset is not None else self.wall)

    def describe(self):
        """给状态接口与看板看的源描述：相机类型、视频流服务状态、录像状态与尺寸帧数。"""
        return {'kind': self.source.get('kind'), 'service': self.base, 'state': self.state,
                'error': self.error, 'size': self.size, 'frames': self.frames,
                'recording': self.recording_state, 'videoService': self.service_state}

    def close(self):
        """停取帧线程，最多等 5 秒；视频流服务那边的相机与录像不受影响。"""
        self.stop_event.set()
        self.thread.join(timeout=5)


class FileSource:
    """把登记过的录像当相机回放：realtime=True 按真实速度播（慢就丢帧），False 则逐帧全解。

    realtime=False 用于离线校验：解码到每一帧，不按时间丢帧，结论可复现。
    循环播放时流时间按圈数叠加（每圈加上片长），所以轮与轮之间不会时间倒流。
    参数：path 录像文件；start_s/end_s 回放窗口（秒）；loop 是否循环；realtime 是否按实时速度；
    wall 墙上时钟；clock 单调时钟。异常：打不开文件、窗口结束不晚于开始时抛 ValueError。
    """
    kind = 'file'

    def __init__(self, path, start_s=0.0, end_s=None, loop=True, realtime=True, wall=time.time, clock=time.monotonic,
                 initial_s=None, sync=None):
        self.path, self.start_s, self.end_s, self.loop_video = str(path), float(start_s), end_s, loop
        self.realtime, self.clock, self.sync = realtime, clock, sync
        self.cap = self._open()
        fps, count = self.cap.get(cv2.CAP_PROP_FPS), self.cap.get(cv2.CAP_PROP_FRAME_COUNT)
        self.duration = count / fps if fps else 0.0
        self.end_s = min(float(end_s), self.duration) if end_s is not None else self.duration
        if self.end_s <= self.start_s:
            raise ValueError('录像回放的结束时间必须晚于开始时间')
        self.initial_s = self.start_s
        self.current_pos = self.start_s
        self.sync_version, self.last_sync_at = None, -1e9
        self.size = (int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        self.loops, self.frames, self.state, self.error = 0, 0, 'streaming', None
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        if initial_s is not None:
            target = max(self.start_s, min(float(initial_s), max(self.start_s, self.end_s - 1e-3)))
            if target > self.start_s + 1e-6:
                self.initial_s = target
                self._seek_to(target)
        # 起始定位跳帧期间不计入回放时钟，定位完成后才开始按真实速度播放
        self.wall0, self.t0 = wall(), clock()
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
        return {'kind': 'file', 'path': Path(self.path).name, 'video': getattr(self, 'video_sha', None),
                'window': [self.start_s, self.end_s], 'loops': self.loops, 'state': self.state,
                'error': self.error, 'size': self.size, 'frames': self.frames, 'realtime': self.realtime}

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
            self.current_pos = video_t
            stream_t = self.loops * (self.end_s - self.start_s) + video_t - self.initial_s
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
            self._follow_board()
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

    def _rebase_clock(self):
        """按当前播放位置重算回放时钟基准，让流时间 t 与真实经过时间重新对齐。

        初始定位与看板快进/跳转都会改变当前文件位置；不重算 t0 的话，流时间会突然比
        真实时间快或慢一截，pump 就会误以为落后而狂丢帧、或误以为超前而长时间睡眠。
        """
        if hasattr(self, 't0'):
            stream_t = self.loops * (self.end_s - self.start_s) + self.current_pos - self.initial_s
            self.t0 = self.clock() - stream_t

    def _seek_to(self, target):
        """顺序 grab 到目标位置（HEVC 用 OpenCV seek 会跳错/读失败，只 grab 不解码，速度约 20 倍速）。"""
        target = max(self.start_s, min(float(target), max(self.start_s, self.end_s - 0.05)))
        if target < self.current_pos - 1.0:
            self.cap.release()
            self.cap = self._open()
            self.loops += 1
            self.current_pos = self.start_s
        if target <= self.current_pos + 0.05:
            self._rebase_clock()
            return True
        while self.current_pos < target - 0.02:
            if self.stop_event.is_set():
                return False
            if not self.cap.grab():
                if not self.loop_video:
                    self.state = 'ended'
                    return False
                self.cap.release()
                self.cap = self._open()
                self.loops += 1
                self.current_pos = self.start_s
                continue
            self.current_pos = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
        self._rebase_clock()
        return True

    def _follow_board(self):
        """每 0.5 秒问一次看板回放进度：只在看板快进/跳转（version 变化）时跳到同一位置。

        不按位置差追帧：看板位置按墙上时钟推进，识别忙时取流线程可能暂时落后；若按
        “落后超过 N 秒就 seek”追，每次 seek 又耗时且期间不产出画面，会变成一直追、画面
        一直不更新的死循环。日常节奏由 pump 自己按流时间丢帧追上即可。
        """
        if self.sync is None or self.clock() - self.last_sync_at < 0.5:
            return
        self.last_sync_at = self.clock()
        try:
            state = self.sync()
        except Exception:
            state = None
        if not state or state.get('kind') != 'replay':
            return
        target = state.get('positionS')
        if target is None:
            return
        target, version = float(target), state.get('version')
        if version != self.sync_version:
            self.sync_version = version
            self._seek_to(target)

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


def open_source(station, data_root, registry, root, realtime=True, start_s=None, sync=None, video_url=None):
    """按工位配置打开视频源：相机类（rtsp/mvs/usb）走视频流服务取帧，file 直接读录像。

    参数：station 工位配置；data_root 数据目录（保留给调用方，相机凭据已归视频流服务）；
    registry 录像登记表；root 工程根（录像相对路径）；realtime 录像是否按实时速度回放；
    start_s 录像起始位置（看板当前回放进度）；sync 回放进度回调；video_url 视频流服务地址。
    异常：录像指纹登记不存在、文件打不开时抛 ValueError；工位配置不合法抛 ValueError。
    """
    from edge.records.videos import find, video_file
    source = station['source']
    if source['kind'] in ('rtsp', 'mvs', 'usb'):
        return ServiceSource(station, video_url)
    entry = find(source['video'], registry)
    path = video_file(entry, root) if entry is not None else None
    if path is None or not path.is_file():
        # PC 下发的录像源可能带 PC 本机路径（同机调试或共享目录时可直接回放）
        local = source.get('videoPath')
        path = Path(local) if local and Path(local).is_file() else None
    if path is None:
        raise ValueError(f'录像未登记且本机找不到录像文件：{source.get("video")}'
                         + (f'（videoPath={source.get("videoPath")}）' if source.get('videoPath') else ''))
    opened = FileSource(path, source.get('startS', 0.0), source.get('endS'),
                        source.get('loop', True), realtime, initial_s=start_s, sync=sync)
    opened.video_sha = source.get('video')
    return opened
