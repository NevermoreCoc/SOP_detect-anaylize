"""视频管理：相机连接预览（RTSP / USB）与测试连接。

预览在 PC 端取流并编码成 JPEG/MJPEG，浏览器只访问本机 PC 服务；相机密码只在本机内存、
platform_data/camera_secrets.json 或环境变量里使用，不写进 source、不随工位下发、不返回页面。
MVS 工业相机由边缘端直连（MVS SDK），PC 端不打开；录像回放由浏览器直接播放。

视觉库（cv2）延迟导入，测试可用假的 opener/encoder 驱动取流与状态机。
"""
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

PREVIEW_WIDTH = 960
PREVIEW_FPS = 10
MAX_SESSIONS = 8
IDLE_S = 90


class OrinFrameUnavailable(RuntimeError):
    """边缘端视频流服务暂时没有画面（相机未就绪或长轮询等待超时）。"""


def jpeg_size(data):
    """从 JPEG 的 SOF 段读宽高，供页面显示预览分辨率；解析不了返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or data[:2] != b'\xff\xd8':
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        index += 2
        if marker in (0xD8, 0xD9):
            continue
        if index + 2 > len(data):
            break
        length = int.from_bytes(data[index:index + 2], 'big')
        if length < 2:
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if index + 7 > len(data):
                return None
            height = int.from_bytes(data[index + 3:index + 5], 'big')
            width = int.from_bytes(data[index + 5:index + 7], 'big')
            return width, height
        index += length
    return None


def _orin_url(video, station_id, suffix=''):
    return f'{video.rstrip("/")}/api/video/stations/{quote(station_id, safe="")}{suffix}'


def _http_reason(error):
    reason = getattr(error, 'reason', error)
    code = getattr(reason, 'errno', None) or getattr(error, 'errno', None)
    if code in (10061, 111):
        return '目标端口拒绝连接（边缘端视频服务没启动，或地址里的端口不对）'
    if code in (10060, 110) or isinstance(reason, TimeoutError) or 'timed out' in str(reason).lower():
        return '连接超时（检查地址、防火墙与边缘端视频服务是否启动）'
    return str(reason)


def fetch_orin_frame(video, station_id, after=0, timeout=2.0, width=PREVIEW_WIDTH, token=None):
    """从边缘端视频流服务取一帧 JPEG（长轮询），返回 (JPEG 字节, 帧号)。"""
    query = urlencode({'after': int(after), 'timeout': float(timeout), 'width': int(width)})
    url = _orin_url(video, station_id, f'/frame.jpg?{query}')
    headers = {'Accept': 'image/jpeg'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                    timeout=max(1.0, float(timeout)) + 5) as response:
            data = response.read()
            number = response.headers.get('X-Frame-No')
    except urllib.error.HTTPError as error:
        raw = error.read().decode('utf-8', errors='replace')
        if error.code == 503:
            raise OrinFrameUnavailable(raw or '边缘端视频服务暂无画面（相机未就绪或等待超时）') from error
        try:
            message = json.loads(raw).get('error') or json.loads(raw).get('detail') or raw
        except (json.JSONDecodeError, AttributeError):
            message = raw
        raise ValueError(f'边缘端视频服务返回 {error.code}：{message}') from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError(f'连不上边缘端视频服务 {video}：{_http_reason(error)}') from error
    if not data:
        raise OrinFrameUnavailable('边缘端视频服务返回了空画面')
    return data, int(number) if number and str(number).isdigit() else int(after) + 1


def fetch_orin_status(video, station_id, token=None, timeout=5):
    """读边缘端视频流服务里工位状态：相机状态、错误原因与帧信息。"""
    url = _orin_url(video, station_id)
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        message = error.read().decode('utf-8', errors='replace')
        raise ValueError(f'边缘端视频服务返回 {error.code}：{message}') from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError(f'连不上边缘端视频服务 {video}：{_http_reason(error)}') from error
    return json.loads(raw.decode('utf-8')) if raw else {}


def _orin_status_error(status_fetcher, video, station_id, token=None):
    try:
        status = status_fetcher(video, station_id, token)
    except Exception:       # noqa: BLE001  状态读不到时保留取帧本身的报错
        return None
    source = status.get('source') if isinstance(status, dict) else None
    if isinstance(source, dict) and source.get('error'):
        return f'边缘端工位 {station_id}：{source["error"]}'
    return None


def orin_snapshot(video, station_id, token=None, timeout=8.0, fetcher=None, status_fetcher=None):
    """经边缘端视频流服务等这个工位取到一帧，供 MVS 等边缘端直连相机测试连接。"""
    fetch = fetcher or fetch_orin_frame
    status = status_fetcher or fetch_orin_status
    deadline = time.monotonic() + timeout
    last = '暂无画面（相机未就绪或等待超时）'
    while time.monotonic() < deadline:
        try:
            data, number = fetch(video, station_id, after=0, timeout=min(1.5, max(0.2, deadline - time.monotonic())),
                                 width=PREVIEW_WIDTH, token=token)
        except OrinFrameUnavailable as error:
            last = str(error)
            detail = _orin_status_error(status, video, station_id, token)
            if detail:
                raise RuntimeError(detail) from error
            time.sleep(0.15)
            continue
        except ValueError as error:
            raise RuntimeError(str(error)) from error
        return data, number, jpeg_size(data)
    detail = _orin_status_error(status, video, station_id, token)
    raise RuntimeError(detail or f'边缘端工位 {station_id} 等待画面超时：{last}')


def _environ(environ=None):
    return os.environ if environ is None else environ


def rtsp_target(source, connection=None, secret=None, password=None, username=None, environ=None):
    """把 source 里的 RTSP 地址补全成可直接打开的地址（占位符用密码替换，不写日志）。"""
    url = str((source or {}).get('url') or '').strip()
    if not url:
        raise ValueError('缺少 RTSP 地址')
    if '{user}' not in url and '{password}' not in url:
        return url
    connection = connection or {}
    secret = secret or {}
    user = username or connection.get('username') or secret.get('user') or ''
    found = password if password not in (None, '') else secret.get('password')
    if not found:
        prefix = str((source or {}).get('credentials') or '').strip()
        env = _environ(environ)
        if prefix and f'{prefix}_PASSWORD' in env:
            user = user or env.get(f'{prefix}_USER', 'admin')
            found = env[f'{prefix}_PASSWORD']
        else:
            hint = f'，或设置环境变量 {prefix}_USER/{prefix}_PASSWORD' if prefix else ''
            raise ValueError(f'缺少相机密码：请在视频管理里填写密码{hint}')
    user = user or 'admin'
    return url.replace('{user}', quote(str(user), safe='')).replace('{password}', quote(str(found), safe=''))


def usb_target(source):
    """USB 相机预览目标：数字设备号按序号，其余按设备路径。"""
    device = (source or {}).get('device')
    if device is None or device == '':
        raise ValueError('USB 相机缺少设备号')
    if isinstance(device, bool):
        raise ValueError('USB 相机设备号无效')
    if isinstance(device, int):
        return device
    text = str(device).strip()
    return int(text) if text.isdigit() else text


def resolve_target(source, connection=None, secret=None, password=None, username=None, environ=None):
    """按 source 解析出 PC 预览可打开的取流目标；不支持的类型给出明确原因。"""
    if not isinstance(source, dict):
        raise ValueError('相机源配置无效')
    kind = source.get('kind')
    if kind == 'mvs':
        raise ValueError('MVS 工业相机由边缘端直连，PC 端暂不支持预览')
    if kind == 'file':
        raise ValueError('录像回放由浏览器直接播放')
    if kind == 'usb':
        return usb_target(source)
    if kind == 'rtsp':
        return rtsp_target(source, connection, secret, password, username, environ)
    raise ValueError(f'不支持的相机类型：{kind}')


def open_capture(target, source=None):
    """按目标打开 OpenCV 取流；RTSP 沿用 source.transport。"""
    import cv2
    if isinstance(target, str) and target.lower().startswith('rtsp://'):
        transport = str((source or {}).get('transport') or 'tcp')
        os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = f'rtsp_transport;{transport}'
        return cv2.VideoCapture(target, cv2.CAP_FFMPEG)
    if isinstance(target, int):
        return cv2.VideoCapture(target)
    return cv2.VideoCapture(str(target))


def encode_jpeg(frame, width=PREVIEW_WIDTH):
    """把一帧缩到指定宽度并编码成 JPEG。"""
    import cv2
    height, source_width = frame.shape[:2]
    if width and source_width > width:
        frame = cv2.resize(frame, (int(width), max(1, round(height * width / source_width))))
    ok, data = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return data.tobytes() if ok else None


class PreviewSession:
    """一路预览会话：后台线程持续读帧，保留最新 JPEG；状态与错误供页面轮询。"""

    def __init__(self, target, opener=open_capture, encoder=encode_jpeg, source=None,
                 width=PREVIEW_WIDTH, fps=PREVIEW_FPS):
        self.target, self.source = target, source
        self.opener, self.encoder, self.width = opener, encoder, width
        self.interval = 1.0 / max(1, fps)
        self.lock = threading.Condition()
        self.jpeg, self.seq, self.size = None, 0, None
        self.state, self.error = 'connecting', None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _fail(self, message):
        with self.lock:
            self.state, self.error = 'error', message
            self.lock.notify_all()

    def _loop(self):
        cap = None
        try:
            cap = self.opener(self.target, self.source)
            if not getattr(cap, 'isOpened', lambda: False)():
                raise RuntimeError('无法打开视频流，请检查地址、端口、账号密码或相机是否在线')
            with self.lock:
                self.state = 'live'
                self.lock.notify_all()
            while not self.stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    raise RuntimeError('读取画面失败，相机可能已断开')
                data = self.encoder(frame, self.width)
                if data:
                    shape = getattr(frame, 'shape', None)
                    with self.lock:
                        self.jpeg, self.seq = data, self.seq + 1
                        if shape and len(shape) >= 2:
                            self.size = (int(shape[1]), int(shape[0]))
                        self.lock.notify_all()
                self.stop_event.wait(self.interval)
        except Exception as error:      # noqa: BLE001  预览失败要落到状态里，不能拖垮服务
            self._fail(str(error) or type(error).__name__)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:       # noqa: BLE001
                    pass

    def wait_frame(self, after=0, timeout=5.0):
        """等一帧帧号大于 after 的新画面；超时或已停止返回 None，失败抛 RuntimeError。"""
        deadline = time.monotonic() + timeout
        with self.lock:
            while self.seq <= after and self.state not in ('error', 'stopped'):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.lock.wait(left)
            if self.state == 'error':
                raise RuntimeError(self.error or '预览失败')
            if self.seq > after:
                return self.jpeg, self.seq
            return None

    def snapshot(self, timeout=8.0):
        """取第一帧 JPEG；连不上或超时给出可读原因。"""
        got = self.wait_frame(0, timeout)
        if got is None:
            raise RuntimeError('等待画面超时，请检查相机地址、端口与网络')
        return got[0]

    def frames(self, timeout=1.0):
        """持续产出最新 JPEG（按帧号推进，不重复发同一帧）。"""
        after = 0
        while not self.stop_event.is_set():
            try:
                got = self.wait_frame(after, timeout)
            except RuntimeError:
                break
            if got is None:
                if self.state in ('error', 'stopped'):
                    break
                continue
            data, after = got
            yield data

    def status(self):
        with self.lock:
            return {'state': self.state, 'error': self.error, 'size': self.size, 'seq': self.seq}

    def stop(self):
        self.stop_event.set()
        with self.lock:
            if self.state != 'error':
                self.state = 'stopped'
            self.lock.notify_all()
        if self.thread.is_alive():
            self.thread.join(timeout=1.5)


class OrinPreviewSession(PreviewSession):
    """通过边缘端视频流服务取帧的预览会话，用于 MVS / 已下发 USB 等边缘端直连相机。"""

    def __init__(self, video, station_id, token=None, width=PREVIEW_WIDTH, fps=PREVIEW_FPS,
                 fetcher=None, status_fetcher=None, connect_timeout_s=10.0):
        super().__init__(f'{video.rstrip("/")}|{station_id}', width=width, fps=fps)
        self.video, self.station_id, self.token = video.rstrip('/'), station_id, token
        self.fetcher = fetcher or fetch_orin_frame
        self.status_fetcher = status_fetcher or fetch_orin_status
        self.connect_timeout_s = connect_timeout_s

    def _detail(self):
        return _orin_status_error(self.status_fetcher, self.video, self.station_id, self.token)

    def _loop(self):
        try:
            after, live_at = 0, None
            pending_at = time.monotonic()
            while not self.stop_event.is_set():
                try:
                    data, after = self.fetcher(self.video, self.station_id, after=after, timeout=1.5,
                                               width=self.width, token=self.token)
                except OrinFrameUnavailable as error:
                    now = time.monotonic()
                    if live_at is not None and now - live_at > 5.0:
                        raise RuntimeError(self._detail() or f'边缘端工位 {self.station_id} 暂无画面（相机可能已断开）')
                    if live_at is None and now - pending_at > self.connect_timeout_s:
                        raise RuntimeError(self._detail() or f'边缘端工位 {self.station_id} 等待画面超时：{error}')
                    self.stop_event.wait(0.25)
                    continue
                except ValueError as error:
                    raise RuntimeError(str(error)) from error
                if self.stop_event.is_set():
                    break
                if not data:
                    continue
                now = time.monotonic()
                with self.lock:
                    self.jpeg, self.seq = data, self.seq + 1
                    if self.state != 'live':
                        self.state = 'live'
                    self.size = jpeg_size(data)
                    self.lock.notify_all()
                live_at = now
                self.stop_event.wait(self.interval)
        except Exception as error:      # noqa: BLE001  预览失败要落到状态里，不能拖垮服务
            self._fail(str(error) or type(error).__name__)


def mjpeg_stream(session, timeout=1.0):
    """把会话的最新画面包成 multipart/x-mixed-replace 流。"""
    for data in session.frames(timeout):
        yield (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
               str(len(data)).encode('ascii') + b'\r\n\r\n' + data + b'\r\n')


class PreviewHub:
    """本机预览会话表：按编号创建、查询、停止，长时间无人访问自动回收。"""

    def __init__(self, opener=open_capture, encoder=encode_jpeg, max_sessions=MAX_SESSIONS, idle_s=IDLE_S):
        self.opener, self.encoder = opener, encoder
        self.max_sessions, self.idle_s = max_sessions, idle_s
        self.lock = threading.RLock()
        self.sessions = {}

    def _prune(self):
        now = time.monotonic()
        with self.lock:
            stale = [sid for sid, row in self.sessions.items() if now - row['at'] > self.idle_s]
            for sid in stale:
                row = self.sessions.pop(sid)
                row['session'].stop()
            while len(self.sessions) >= max(1, self.max_sessions):
                oldest = min(self.sessions, key=lambda key: self.sessions[key]['at'])
                self.sessions.pop(oldest)['session'].stop()

    def track(self, session):
        """登记一路已建好的预览会话（本地取流或经边缘端取流）并启动它。"""
        self._prune()
        sid = secrets.token_urlsafe(9)
        session.start()
        with self.lock:
            self.sessions[sid] = {'session': session, 'at': time.monotonic()}
        return sid, session

    def start(self, target, source=None):
        return self.track(PreviewSession(target, self.opener, self.encoder, source=source))

    def _row(self, sid):
        with self.lock:
            row = self.sessions.get(sid)
            if row is None:
                raise KeyError(f'预览会话 {sid}')
            row['at'] = time.monotonic()
            return row

    def session(self, sid):
        return self._row(sid)['session']

    def status(self, sid):
        return self.session(sid).status()

    def snapshot(self, sid, timeout=8.0):
        return self.session(sid).snapshot(timeout)

    def stop(self, sid):
        with self.lock:
            row = self.sessions.pop(sid, None)
        if row is not None:
            row['session'].stop()
            return True
        return False

    def close_all(self):
        with self.lock:
            rows = list(self.sessions.values())
            self.sessions.clear()
        for row in rows:
            row['session'].stop()
