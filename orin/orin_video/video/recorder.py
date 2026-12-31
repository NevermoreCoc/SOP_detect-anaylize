"""工位录像：把取流线程拿到的帧按墙钟切段编码存盘，供 PC 拉取后抽帧、标注、再训练。

职责与位置：属于视频流服务（orin_video）。挂在 video.camera.CameraSource 上，取流线程
每拿到一帧就调用 offer()；编码与写盘在本模块自己的线程里做，队列满了丢帧并计数，
**永远不拖慢取流**。检测服务不碰相机也不录像，只从本服务的帧接口取画面做识别。
边界：只存画面，不做识别与判定；录不录、录多大由工位配置的 recording 段决定。
缺省值（DEFAULTS，用户 2026-12-15 认可的“标准”档）兼顾再训练、追溯和链路负担：
10 帧/秒与识别采样同频；宽 1224 是 MV-CS050 原图 2448×2048 的一半（检测模型输入 640，不损失训练信息）；
4 Mbps H.264 约 1.8 GB/小时；本机配额 20 GB 约存 11 小时，AGX Orin 自带 64 GB eMMC 也放得下。

落盘布局（folder 默认 platform_data/stations/<工位>/recordings/；本机 config/local/.env 的
recording.dir 可改到大容量盘，实际写到 <dir>/<工位>/，PC 下发工位配置不会覆盖这个路径）：
  <工位>_<YYYYmmdd-HHMMSS>.mkv          一段录像（H.264；Jetson 硬件编码，其他机器 OpenCV）
  <工位>_<YYYYmmdd-HHMMSS>.frames.csv   逐帧墙钟时间：frame,wall（秒，Unix 时间）
  segments.jsonl                        段索引（只追加）：段落盘一行 type=segment，配额删除一行 type=removed

为什么要逐帧时间：编码器按固定帧率（索引里的 nominalFps）给帧打时间戳，相机实际帧率（索引里的 fps）
有波动，录像里的时间会慢慢偏离真实时间；轮记录用的是墙钟（与 CameraSource.wall_time 同一基准），
所以按 frames.csv 对齐才准：录像内第 n 帧的播放时间是 n / nominalFps，墙钟是 frames.csv 第 n 行。
段按墙钟整点对齐切（segmentS 的整数倍），断电时最多丢最后一段的尾巴；mkv 容器被中断也能读出已写部分。
"""
import datetime
import json
import logging
import math
import os
import queue
import re
import shutil
import threading
import time
from pathlib import Path

from video.settings import SETTINGS
from video.storage import append_line

log = logging.getLogger('video.recorder')

BACKENDS = ('auto', 'gstreamer-nv', 'opencv')
DEFAULTS = {'fps': 10, 'width': 1224, 'bitrateKbps': 4000, 'quotaGB': 20, 'segmentS': 300, 'keyframeEveryS': 1.0,
            'backend': 'auto', 'dir': None}
INDEX = 'segments.jsonl'
VIDEO_SUFFIX = '.mkv'
FRAMES_SUFFIX = '.frames.csv'
FRAME_LINE = re.compile(r'(\d+),(\d+\.\d{3})')
QUEUE_SECONDS = 2.0      # 编码跟不上时最多积压约 2 秒的帧，再多就丢
REOPEN_PAUSE_S = 5.0     # 编码器打不开时，隔这么久再试，避免每帧都重试
SPACE_CHECK_INTERVAL_S = 5.0   # 写段过程中周期检查挂载与剩余空间的间隔（秒）


def recording_errors(recording):
    """校验工位配置的 recording 段，返回问题清单；None（没配）表示不录像。

    没写的字段用 DEFAULTS；写了的检查类型与范围。没启用时也检查，免得启用那天才发现写错。
    width 写 null 表示按相机原尺寸录。
    """
    if recording is None:
        return []
    if not isinstance(recording, dict):
        return ['recording 必须是对象']
    found = []
    enabled = recording.get('enabled', False)
    if not isinstance(enabled, bool):
        found.append('recording.enabled 必须是 true 或 false')
    for key in ('fps', 'quotaGB', 'segmentS', 'keyframeEveryS'):
        value = recording.get(key)
        if value is not None and (type(value) not in (int, float) or value <= 0):
            found.append(f'recording.{key} 必须是正数')
    bitrate = recording.get('bitrateKbps')
    if bitrate is not None and (type(bitrate) is not int or bitrate <= 0):
        found.append('recording.bitrateKbps 必须是正整数（千比特/秒）')
    segment = recording.get('segmentS')
    if type(segment) in (int, float) and 0 < segment < 10:
        found.append('recording.segmentS 不能小于 10 秒')
    width = recording.get('width')
    if width is not None and (type(width) is not int or width < 160 or width % 2):
        found.append('recording.width 必须是不小于 160 的偶数，或留空（按相机原尺寸录）')
    if recording.get('backend', 'auto') not in BACKENDS:
        found.append(f'recording.backend 必须是 {BACKENDS} 之一')
    folder = recording.get('dir')
    if folder is not None and not (isinstance(folder, str) and folder.strip()):
        found.append('recording.dir 必须是目录路径，或留空（放在 platform_data 下）')
    return found


def recording_settings(station):
    """工位启用了录像就返回补齐默认值的 recording 段，否则返回 None。配置须已通过 recording_errors。"""
    recording = station.get('recording')
    if not isinstance(recording, dict) or recording.get('enabled') is not True:
        return None
    return {**DEFAULTS, **recording}


def recording_folder(station, data_root, root=None):
    """录像目录：本机 settings.recording.dir 优先，写到 <root>/<工位>/；没配时放 <data_root>/<工位>/recordings。

    root 参数供测试或临时覆盖。生产路径放在本机 settings，不进工位配置，PC 下发换型不会把录像目录改回默认。
    """
    recording = station.get('recording') or {}
    if root is None:
        root = SETTINGS['recording']['dir'] or recording.get('dir') or ''
    return Path(root) / station['id'] if root else Path(data_root) / station['id'] / 'recordings'


def check_storage(folder, require_mount='', min_free_percent=None, is_mount=os.path.ismount,
                  disk_usage=shutil.disk_usage):
    """校验录像目录位于已挂载的存储上，且剩余空间不低于 min_free_percent；不满足抛 OSError。"""
    folder_path = Path(folder)
    if require_mount:
        mount_path = Path(require_mount)
        folder_abs = os.path.normpath(os.path.abspath(str(folder_path)))
        mount_abs = os.path.normpath(os.path.abspath(str(mount_path)))
        try:
            inside = os.path.commonpath([folder_abs, mount_abs]) == mount_abs
        except ValueError:
            inside = False
        if not inside:
            raise OSError(f'录像目录 {folder_path} 不在要求的挂载点 {mount_path} 下')
        if not is_mount(str(mount_path)):
            raise OSError(f'录像挂载点未挂载，拒绝写入系统盘：{mount_path}')
    if min_free_percent is not None:
        probe = folder_path
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.exists() and require_mount:
            probe = Path(require_mount)
        usage = disk_usage(str(probe))
        free_pct = (usage.free / usage.total * 100.0) if usage.total > 0 else 0.0
        if free_pct < float(min_free_percent):
            raise OSError(f'录像磁盘剩余空间不足（{free_pct:.1f}% < {float(min_free_percent):.1f}%），停止录像：{probe}')


def output_size(size, width):
    """录像尺寸：width 为空就用原尺寸；否则按宽等比缩放，高取偶数（H.264 要求）。"""
    w, h = size
    if not width or width >= w:
        return (w - w % 2, h - h % 2)
    return (width, max(2, int(round(h * width / w / 2)) * 2))


def choose_backend(wanted, gstreamer, jetson):
    """auto：Jetson 且 OpenCV 带 GStreamer 时用硬件编码，否则用 OpenCV 自带编码（开发调试用）。"""
    if wanted != 'auto':
        if wanted == 'gstreamer-nv' and not gstreamer:
            raise RuntimeError('这台机器的 OpenCV 没有 GStreamer 支持，不能用 backend=gstreamer-nv')
        return wanted
    return 'gstreamer-nv' if gstreamer and jetson else 'opencv'


def gst_pipeline(path, bitrate_kbps, gop_frames):
    """Jetson 硬件编码管线：BGR → BGRx → NVMM NV12 → nvv4l2h264enc → mkv 文件。

    每 gop_frames 帧一个 IDR 并重复 SPS/PPS，PC 端可在关键帧处无损剪切、从任意段开头解码。
    两个实测约束（MV-CS050 + JetPack 5 OpenCV 4.5.4）：管线要显式写 appsrc，OpenCV 不会补；
    nvvidconv 不接受 BGR，必须先转成 BGRx，直接声明 BGR 会报 could not link videoconvert to nvvconv。
    """
    return ('appsrc ! videoconvert ! video/x-raw,format=BGRx ! nvvidconv ! video/x-raw(memory:NVMM),format=NV12 ! '
            f'nvv4l2h264enc bitrate={int(bitrate_kbps) * 1000} control-rate=1 iframeinterval={int(gop_frames)} '
            f'idrinterval={int(gop_frames)} insert-sps-pps=true ! h264parse ! matroskamux ! '
            f'filesink location="{path}"')


def open_writer(path, backend, fps, size, bitrate_kbps, keyframe_every_s):
    """打开一段录像的编码器，返回 (writer, 实际后端名)；打不开抛 RuntimeError。

    auto 模式下硬编管线打不开时退回 OpenCV 自带编码：Jetson 上先加载 torch/TensorRT 后，
    GStreamer 的 nvvidconv/nvv4l2 插件可能因静态 TLS 不足而加载失败（"cannot allocate memory
    in static TLS block"），这时不该让整个录像不可用。显式指定 gstreamer-nv 则保持报错，不静默降级。
    """
    import cv2
    from video.camera import has_gstreamer, is_jetson
    chosen = choose_backend(backend, has_gstreamer(), is_jetson())
    if chosen == 'gstreamer-nv':
        gop = max(1, int(round(fps * keyframe_every_s)))
        writer = cv2.VideoWriter(gst_pipeline(path, bitrate_kbps, gop), cv2.CAP_GSTREAMER, 0, float(fps), size, True)
        if writer.isOpened():
            return writer, chosen
        writer.release()
        if backend != 'auto':
            raise RuntimeError(f'无法打开录像编码器（gstreamer-nv）：{path}')
    # 开发调试用：pip 版 OpenCV 多半没有 H.264 编码器，用 MPEG-4 Part 2，码率由 OpenCV 自定
    writer = cv2.VideoWriter(str(path), cv2.CAP_FFMPEG, cv2.VideoWriter_fourcc(*'mp4v'), float(fps), size)
    if not writer.isOpened():
        raise RuntimeError(f'无法打开录像编码器（opencv）：{path}')
    return writer, 'opencv'


def resize(frame, size):
    """缩放到录像尺寸；尺寸相同就原样返回。"""
    if (frame.shape[1], frame.shape[0]) == size:
        return frame
    import cv2
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def iso(wall):
    """Unix 秒 → 带时区的本地 ISO 时间（毫秒）。"""
    return datetime.datetime.fromtimestamp(wall).astimezone().isoformat(timespec='milliseconds')


def read_frames(path):
    """读逐帧时间文件，返回 [(帧号, 墙钟秒)]；写了一半的行（断电）丢掉。

    按写入格式（墙钟固定 3 位小数）整行匹配：截断的行即使还能解析成数字也不会被当真。
    """
    rows = []
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return rows
    for line in lines[1:]:
        matched = FRAME_LINE.fullmatch(line)
        if matched:
            rows.append((int(matched.group(1)), float(matched.group(2))))
    return rows


class Segment:
    """正在写的一段：编码器、逐帧时间文件、起止墙钟。"""

    def __init__(self, folder, name, writer, backend, size, end_wall):
        self.name, self.writer, self.backend, self.size, self.end_wall = name, writer, backend, size, end_wall
        self.video = Path(folder) / (name + VIDEO_SUFFIX)
        self.frames_path = Path(folder) / (name + FRAMES_SUFFIX)
        self.frames_file = open(self.frames_path, 'w', encoding='utf-8', newline='\n')
        self.frames_file.write('frame,wall\n')
        self.count, self.first, self.last, self.dropped, self.last_flush = 0, None, None, 0, None

    def write(self, frame, wall):
        self.writer.write(frame)
        self.frames_file.write(f'{self.count},{wall:.3f}\n')
        self.count += 1
        self.first = wall if self.first is None else self.first
        self.last = wall
        if self.last_flush is None or wall - self.last_flush >= 1.0:
            self.frames_file.flush()       # 每秒落一次盘：断电时逐帧时间与已编码画面差不多一样长
            self.last_flush = wall

    def close(self):
        try:
            self.writer.release()
        finally:
            self.frames_file.close()


class Recorder:
    """一个工位的录像器：取流线程调 offer()，自己的线程编码写盘、切段、按配额清理。

    参数：station_id 工位；config recording_settings() 的结果；folder 录像目录；
    writer_factory 打开编码器的函数（签名同 open_writer，测试可注入替身）；wall 墙上时钟（只用于日志时间）。
    线程模型：一条守护线程；offer() 只做限帧与入队，不阻塞。编码器打不开时进入 error 状态，
    隔 REOPEN_PAUSE_S 再试，期间的帧计入 dropped。
    """

    def __init__(self, station_id, config, folder, writer_factory=open_writer, wall=time.time,
                 require_mount=None, min_free_percent=None, is_mount=os.path.ismount, disk_usage=shutil.disk_usage):
        self.station_id, self.config, self.folder = station_id, config, Path(folder)
        self.writer_factory, self.wall = writer_factory, wall
        self.require_mount = require_mount or ''
        self.min_free_percent = min_free_percent
        self.is_mount, self.disk_usage = is_mount, disk_usage
        self.period = 1.0 / float(config['fps'])
        self.queue = queue.Queue(maxsize=max(2, int(math.ceil(config['fps'] * QUEUE_SECONDS))))
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.current, self.next_due, self.retry_after = None, None, None
        self.state, self.error, self.dropped, self.written = 'starting', None, 0, 0
        self._last_error_logged, self._last_space_check = None, None
        if self.require_mount:
            try:
                check_storage(self.folder, require_mount=self.require_mount, min_free_percent=None,
                              is_mount=self.is_mount, disk_usage=self.disk_usage)
            except OSError as error:
                log.warning('工位 %s 录像拒绝启动：%s', station_id, error)
                raise
        self.folder.mkdir(parents=True, exist_ok=True)
        self.recover()
        if self.min_free_percent is not None:
            self.enforce_quota()
            try:
                check_storage(self.folder, require_mount=self.require_mount, min_free_percent=self.min_free_percent,
                              is_mount=self.is_mount, disk_usage=self.disk_usage)
            except OSError as error:
                self._set_error(str(error))
        self.thread = threading.Thread(target=self.run, name=f'recorder-{station_id}', daemon=True)

    def _set_error(self, message):
        """置录像错误态；同类原因变化时才记一次 warning，避免每帧刷屏。"""
        self.state, self.error = 'error', message
        if message != self._last_error_logged:
            log.warning('工位 %s 录像异常：%s', self.station_id, message)
            self._last_error_logged = message

    def _mark_recording(self):
        """置为正常录像态；若此前处于异常态则记一条恢复日志。"""
        if self._last_error_logged is not None:
            log.info('工位 %s 录像恢复正常', self.station_id)
            self._last_error_logged = None
        self.state, self.error = 'recording', None

    def start(self):
        self.thread.start()
        return self

    # 取流线程调用 -------------------------------------------------------------
    def offer(self, frame, wall):
        """取流线程每帧调用：按录像帧率挑帧入队；队列满就丢这一帧并计数。不阻塞、不抛异常。"""
        if self.next_due is not None and wall < self.next_due - self.period * 0.25:
            return
        # 落后超过一帧就从当前帧重新起算，不为追赶而连收多帧
        self.next_due = wall + self.period if self.next_due is None or wall - self.next_due >= self.period \
            else self.next_due + self.period
        try:
            self.queue.put_nowait((frame, wall))
        except queue.Full:
            self.dropped += 1
            if self.current is not None:
                self.current.dropped += 1

    # 录像线程 ---------------------------------------------------------------
    def run(self):
        if self.state == 'starting':
            self.state = 'recording'
        try:
            while not self.stop_event.is_set() or not self.queue.empty():
                try:
                    frame, wall = self.queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                self.write(frame, wall)
        finally:
            self.close_segment()
            self.state = 'stopped'

    def write(self, frame, wall):
        """写一帧：需要时先切段；编码器或磁盘条件异常就丢帧并记下原因，等一会儿再试。"""
        if self.retry_after is not None and wall < self.retry_after:
            self.dropped += 1
            return
        if self.current is not None and (self.require_mount or self.min_free_percent is not None) and (
                self._last_space_check is None or wall - self._last_space_check >= SPACE_CHECK_INTERVAL_S):
            try:
                check_storage(self.folder, require_mount=self.require_mount, min_free_percent=self.min_free_percent,
                              is_mount=self.is_mount, disk_usage=self.disk_usage)
            except OSError as error:
                self.close_segment()
                self._set_error(str(error))
                self.retry_after = wall + REOPEN_PAUSE_S
                self.dropped += 1
                return
            self._last_space_check = wall
        size = (frame.shape[1], frame.shape[0])
        target = output_size(size, self.config['width'])
        if self.current is None or wall >= self.current.end_wall or self.current.size != target:
            self.close_segment()
            try:
                self.open_segment(wall, target)
            except Exception as error:       # 编码器、磁盘问题都只影响录像，不影响取流与判定
                self._set_error(str(error))
                self.retry_after = wall + REOPEN_PAUSE_S
                self.dropped += 1
                return
        self.retry_after = None
        try:
            self.current.write(resize(frame, target), wall)
            self.written += 1
            self._mark_recording()
        except Exception as error:
            self._set_error(f'写录像失败：{error}')
            self.close_segment()
            self.retry_after = wall + REOPEN_PAUSE_S

    def open_segment(self, wall, size):
        if self.require_mount:
            check_storage(self.folder, require_mount=self.require_mount, min_free_percent=None,
                          is_mount=self.is_mount, disk_usage=self.disk_usage)
        if self.min_free_percent is not None:
            self.enforce_quota()
            check_storage(self.folder, require_mount=self.require_mount, min_free_percent=self.min_free_percent,
                          is_mount=self.is_mount, disk_usage=self.disk_usage)
        if self.require_mount or self.min_free_percent is not None:
            self._last_space_check = wall
        segment_s = float(self.config['segmentS'])
        end_wall = (math.floor(wall / segment_s) + 1) * segment_s
        name = f'{self.station_id}_{datetime.datetime.fromtimestamp(wall).strftime("%Y%m%d-%H%M%S")}'
        if (self.folder / (name + VIDEO_SUFFIX)).exists():
            name += f'-{int(wall * 1000) % 1000:03d}'
        path = self.folder / (name + VIDEO_SUFFIX)
        writer, backend = self.writer_factory(path, self.config['backend'], self.config['fps'], size,
                                              self.config['bitrateKbps'], self.config['keyframeEveryS'])
        self.current = Segment(self.folder, name, writer, backend, size, end_wall)

    def close_segment(self):
        """收尾当前段：关编码器、写索引、按配额清理。没写进任何帧的段直接删掉。"""
        segment, self.current = self.current, None
        if segment is None:
            return
        try:
            segment.close()
        except Exception as error:
            self.error = f'关闭录像段失败：{error}'
        if segment.count == 0:
            for path in (segment.video, segment.frames_path):
                path.unlink(missing_ok=True)
            return
        self.index_segment(segment.name, segment.count, segment.first, segment.last, segment.size,
                           segment.backend, segment.dropped)
        self.enforce_quota()

    def index_segment(self, name, count, first, last, size, backend, dropped, recovered=False):
        video = self.folder / (name + VIDEO_SUFFIX)
        span = last - first if count > 1 else 0.0
        record = {'type': 'segment', 'station': self.station_id, 'file': video.name, 'frames': name + FRAMES_SUFFIX,
                  'startWall': round(first, 3), 'endWall': round(last, 3),
                  'start': iso(first), 'end': iso(last), 'frameCount': count,
                  'fps': round((count - 1) / span, 3) if span > 0 else None,
                  'nominalFps': float(self.config['fps']),
                  'size': list(size) if size else None, 'bytes': video.stat().st_size if video.exists() else 0,
                  'backend': backend, 'dropped': dropped, 'at': iso(self.wall())}
        if recovered:
            record['recovered'] = True
        with self.lock:
            append_line(self.folder / INDEX, record)

    # 索引与清理 ---------------------------------------------------------------
    def segments(self):
        """当前还在盘上的段（按开始时间排序）。"""
        return list_segments(self.folder)

    def enforce_quota(self):
        """总大小超过 quotaGB 就从最旧的段删起；删除写一行 type=removed。"""
        quota = float(self.config['quotaGB']) * 1024 ** 3
        kept = self.segments()
        total = sum(s['bytes'] for s in kept)
        while kept and total > quota:
            oldest = kept.pop(0)
            for name in (oldest['file'], oldest['frames']):
                path = self.folder / name
                if path.exists():
                    path.unlink()
            total -= oldest['bytes']
            with self.lock:
                append_line(self.folder / INDEX, {'type': 'removed', 'file': oldest['file'], 'reason': 'quota',
                                                  'at': iso(self.wall())})

    def recover(self):
        """启动时补登上次没收尾的段（断电、被杀进程）：有视频和逐帧时间、但索引里没有的。"""
        known = {s['file'] for s in read_index(self.folder) if s.get('type') == 'segment'}
        for video in sorted(self.folder.glob('*' + VIDEO_SUFFIX)):
            if video.name in known:
                continue
            name = video.name[:-len(VIDEO_SUFFIX)]
            rows = read_frames(self.folder / (name + FRAMES_SUFFIX))
            if not rows:
                continue
            self.index_segment(name, len(rows), rows[0][1], rows[-1][1], None, None, 0, recovered=True)

    def status(self):
        """给状态接口看：录像状态、当前段、累计丢帧、盘上段数与大小。"""
        current = self.current
        kept = self.segments()
        return {'state': self.state, 'error': self.error, 'dropped': self.dropped, 'written': self.written,
                'current': {'file': current.video.name, 'frames': current.count,
                            'start': iso(current.first) if current.first else None} if current else None,
                'segments': len(kept), 'bytes': sum(s['bytes'] for s in kept)}

    def close(self):
        """停录像线程：先把队列里的帧写完再收尾当前段，最多等 10 秒。"""
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=10)


def list_segments(folder):
    """读段索引，去掉已删除的，按开始时间排序。录像接口与 Recorder 共用。"""
    records = read_index(folder)
    removed = {r['file'] for r in records if r.get('type') == 'removed'}
    kept = {}
    for r in records:
        if r.get('type') == 'segment' and r['file'] not in removed:
            kept[r['file']] = r
    return sorted(kept.values(), key=lambda r: r['startWall'])


def read_index(folder):
    """逐行读段索引；写了一半的行（断电）跳过，不让一行坏数据挡住整个录像目录。"""
    path = Path(folder) / INDEX
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records
