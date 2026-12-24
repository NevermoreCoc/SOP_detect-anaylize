"""Orin 主动向看板上报：运行状态心跳、实时事件、轮记录与关键帧、预览画面、轮进行中的实时关键帧。

职责与位置：本模块挂在 EventHub 上做 sink（见 edge/runtime/events.py），把运行时发布的事件
转发到看板 HTTP 接口；上报只读取运行时已产出的结果，不参与识别与判定。
边界：网络不通只是上报失败，本机判定与落盘照常（断网可独立运行），重试由本模块自己扛。
线程模型：每个工位五条守护线程——status 心跳、events 事件、cycles 轮记录、preview 预览、keyframes 实时关键帧；
上报永远不在运行时线程里做，避免网络卡住拖慢取流与判定。
"""
import logging
import queue
import threading
import time
from pathlib import Path
from urllib.parse import quote

from edge.reporting.protocol import post
from edge.tools.settings import SETTINGS

log = logging.getLogger('edge.reporting.uplink')
WARN_REPEAT_S = 60.0
KEYFRAME_ATTEMPTS = 10   # 一张实时关键帧最多发这么多次；轮记录里还会再传一次，放弃不丢证据

class StationUplink:
    """单个工位向看板上报的实现（EventHub 的 sink）。

    参数：station_id 工位；board_url 看板地址（去掉尾部斜杠）；cycle_store 轮记录存储
    （上报轮记录与关键帧时按轮号取文件）；status_provider 无参函数，返回状态字典；
    token 访问令牌；poster HTTP 发送函数（可注入测试）；settings 进程级运行参数。
    线程模型：不用线程池，五条固定守护线程各管一件事；队列满与预览积压都按“丢最旧”处理，
    保证上报侧永远不反压运行时。
    """

    def __init__(self, station_id, board_url, cycle_store, status_provider, token=None, poster=post, settings=None,
                 clock=time.monotonic, warn_repeat_s=WARN_REPEAT_S, on_board_reply=None):
        self.station_id = station_id
        self.board_url, self.cycle_store, self.status_provider = board_url.rstrip('/'), cycle_store, status_provider
        self.token, self.poster = token, poster
        self.on_board_reply = on_board_reply
        self.tuning = (settings or SETTINGS)['uplink']
        self.clock, self.warn_repeat_s = clock, warn_repeat_s
        self._log_lock, self._failures = threading.Lock(), {}
        self.events, self.cycles = queue.Queue(maxsize=self.tuning['eventQueueSize']), queue.Queue()
        self.stop_event = threading.Event()
        self.jpeg_cond = threading.Condition()
        self.latest_jpeg, self.jpeg_seq = None, 0
        self.keyframe_cond = threading.Condition()
        self.keyframes = {}          # 待发的实时关键帧：{文件名: 帧}，同一步只留最新一张，只装当前一轮的
        self.keyframe_skip = None    # 看板没有实时关键帧接口时，记下这一轮的标识，本轮不再发
        self.threads = []

    def _log_error(self, channel, error):
        """上报失败记 warning：首次、原因变化或超过限频间隔才写，避免后台重试刷屏。"""
        now = self.clock()
        text = str(error)
        with self._log_lock:
            prev = self._failures.get(channel)
            count = (prev['count'] + 1) if prev else 1
            should_log = prev is None or text != prev['error'] or (now - prev['last_warn'] >= self.warn_repeat_s)
            last_warn = now if should_log else prev['last_warn']
            self._failures[channel] = {'count': count, 'last_warn': last_warn, 'error': text}
        if should_log:
            log.warning('工位 %s 看板上报(%s)失败（连续 %d 次）：%s', self.station_id, channel, count, text)

    def _log_ok(self, channel):
        """此前处于失败状态时，恢复成功记一条 info。"""
        with self._log_lock:
            prev = self._failures.pop(channel, None)
        if prev is not None:
            log.info('工位 %s 看板上报(%s)恢复正常（此前连续失败 %d 次）',
                     self.station_id, channel, prev['count'])

    def _url(self, suffix):
        """拼看板接口地址；工位标识做 URL 转义，防止奇怪的 id 破坏路径。"""
        station = quote(self.station_id, safe='')
        return f'{self.board_url}/api/edge/stations/{station}/{suffix}'

    def on_event(self, event):
        """EventHub 回调：按事件类型分到事件队列或轮次队列（在发布线程里调用，必须非阻塞）。

        轮记录单独走一条队列，因为它要先取整条记录与关键帧文件再发，比普通事件重，
        混在一起会拖慢实时事件的可见性。事件队列满了丢最旧一条，页面看的是当下。
        一轮开始、结束或作废时，还没发出去的实时关键帧就没用了（正式的随轮记录上传），一并清掉。
        """
        event = dict(event)
        if event.get('type') in ('cycle_started', 'cycle_closed', 'cycle_discarded'):
            with self.keyframe_cond:
                self.keyframes.clear()
        if event.get('type') == 'cycle_closed':
            self.cycles.put(event)
            return
        if self.events.full():
            try:
                self.events.get_nowait()
            except queue.Empty:
                pass
        self.events.put_nowait(event)

    def on_jpeg(self, data):
        """EventHub 回调：只留最新一帧预览并唤醒预览线程（旧的直接覆盖，允许丢帧）。"""
        with self.jpeg_cond:
            self.latest_jpeg, self.jpeg_seq = data, self.jpeg_seq + 1
            self.jpeg_cond.notify_all()

    def on_keyframe(self, item):
        """EventHub 回调：把一张实时关键帧放进待发列表并唤醒发送线程；换轮时清掉旧轮的。"""
        with self.keyframe_cond:
            if item['cycle'] == self.keyframe_skip:
                return
            if any(waiting['cycle'] != item['cycle'] for waiting in self.keyframes.values()):
                self.keyframes.clear()
            self.keyframes[item['file']] = {**item, 'attempts': 0}
            self.keyframe_cond.notify_all()

    def send_status(self):
        """发一次状态心跳，返回看板响应（JSON 或空字典）。异常由调用方吞掉并等下一拍。"""
        return self.poster(self._url('status'), token=self.token, payload=self.status_provider(),
                           timeout=self.tuning['statusTimeoutS'])

    def _apply_status_reply(self, reply):
        """读取看板在状态心跳响应里带回的显示偏好（画面旋转角度），转给运行时。"""
        if self.on_board_reply is None or not isinstance(reply, dict):
            return
        display = reply.get('display')
        rotation = display.get('rotation') if isinstance(display, dict) else None
        if type(rotation) is int and rotation in (0, 90, 180, 270):
            self.on_board_reply(rotation)

    def send_event(self, event):
        """发一条实时事件，工位字段由这里补上，事件本身不变。"""
        return self.poster(self._url('events'), token=self.token,
                           payload={**event, 'station': self.station_id}, timeout=self.tuning['eventTimeoutS'])

    def send_preview(self, data):
        """发一张预览 JPEG（请求体直接是图片字节）。"""
        return self.poster(self._url('preview.jpg'), token=self.token, body=data,
                           content_type='image/jpeg', timeout=self.tuning['previewTimeoutS'])

    def send_keyframe(self, item):
        """发一张实时关键帧：地址里带轮标识、文件名和流内秒数，请求体直接是图片字节。"""
        cycle, name = quote(item['cycle'], safe=''), quote(item['file'], safe='')
        return self.poster(self._url(f'live/{cycle}/keyframes/{name}?t={item["t"]:.3f}'), token=self.token,
                           body=item['data'], content_type='image/jpeg', timeout=self.tuning['keyframeTimeoutS'])

    def send_cycle(self, event):
        """发一轮：先发整条轮记录，再逐个发关键帧图片，最后补一条 cycle_closed 事件。

        参数：event 来自 EventHub 的 cycle_closed（含轮号 id）。
        顺序有意如此：看板先拿到结论，图片随后补齐；某张关键帧发失败会让整轮重试，
        重试同号同内容是幂等的（CycleStore.ingest 也按这个假设设计）。
        异常：本机查不到这条轮时抛 KeyError，关键帧文件缺失抛 OSError，都交给 _retry 重试。
        """
        cycle_id = event['id']
        record = self.cycle_store.find(self.station_id, cycle_id)
        cycle = quote(cycle_id, safe='')
        self.poster(self._url(f'cycles/{cycle}'), token=self.token, payload=record,
                    timeout=self.tuning['cycleTimeoutS'])
        for item in record.get('keyframes', {}).values():
            name = item.get('file')
            if not name:
                continue
            path = Path(self.cycle_store.keyframe_dir(self.station_id, cycle_id)) / name
            self.poster(self._url(f'cycles/{cycle}/keyframes/{quote(name, safe="")}'), token=self.token,
                        body=path.read_bytes(), content_type='image/jpeg',
                        timeout=self.tuning['keyframeTimeoutS'])
        self.send_event(event)

    def _retry(self, action, channel='events'):
        """反复重试一个上报动作直到成功或收到停止信号；每次失败按 retryS 退避。

        只捕 ValueError / KeyError / OSError：前者是 protocol.post 统一包装出的传输与接口错误，
        后者是本机文件问题；其它异常（代码 bug）不吞掉，让它冒出来被看见。
        """
        while not self.stop_event.is_set():
            try:
                action()
                self._log_ok(channel)
                return
            except (ValueError, KeyError, OSError) as exc:
                self._log_error(channel, exc)
                self.stop_event.wait(self.tuning['retryS'])

    def _event_loop(self):
        """事件线程：从队列取一条事件，带到成功为止（该工位的事件有序，不能跳过）。"""
        while not self.stop_event.is_set():
            try:
                event = self.events.get(timeout=self.tuning['idleWaitS'])
            except queue.Empty:
                continue
            self._retry(lambda: self.send_event(event), channel='events')

    def _status_loop(self):
        """心跳线程：独立发送；单个事件或轮次持续失败时，看板仍能区分在线与断连。

        心跳失败不重试，等下一个心跳周期再来——心跳本身就是周期性的，堆积重试没有意义。
        """
        while not self.stop_event.is_set():
            try:
                reply = self.send_status()
                self._apply_status_reply(reply)
                self._log_ok('status')
            except (ValueError, KeyError, OSError) as exc:
                self._log_error('status', exc)
            self.stop_event.wait(self.tuning['heartbeatS'])

    def _cycle_loop(self):
        """轮记录线程：一轮发完（记录 + 关键帧）再取下一轮，避免多条轮交错上传。"""
        while not self.stop_event.is_set():
            try:
                event = self.cycles.get(timeout=self.tuning['idleWaitS'])
            except queue.Empty:
                continue
            self._retry(lambda: self.send_cycle(event), channel='cycles')

    def _preview_loop(self):
        """预览线程：只发最新一帧，序号没变就等；发失败就等一会儿直接换下一帧，不补发旧画面。"""
        seq = 0
        while not self.stop_event.is_set():
            with self.jpeg_cond:
                if self.jpeg_seq == seq and not self.stop_event.is_set():
                    self.jpeg_cond.wait(timeout=self.tuning['idleWaitS'])
                if self.stop_event.is_set():
                    return
                if self.jpeg_seq == seq:
                    continue
                seq, data = self.jpeg_seq, self.latest_jpeg
            try:
                self.send_preview(data)
                self._log_ok('preview')
            except (ValueError, KeyError, OSError) as exc:
                self._log_error('preview', exc)
                self.stop_event.wait(self.tuning['idleWaitS'])

    def _keyframe_loop(self):
        """实时关键帧线程：逐张发送，失败的排到队尾重试，看板没有这个接口时本轮不再发。

        发送期间帧仍留在待发列表里，发完再按“还是不是同一张”决定去留：途中换了轮或换了更新的帧，
        列表里已经不是它，旧图就不会被放回去。
        """
        while not self.stop_event.is_set():
            with self.keyframe_cond:
                if not self.keyframes:
                    self.keyframe_cond.wait(timeout=self.tuning['idleWaitS'])
                item = next(iter(self.keyframes.values()), None)
            if item is None:
                continue
            try:
                self.send_keyframe(item)
                self._log_ok('keyframes')
                failure = None
            except (ValueError, KeyError, OSError) as exc:
                self._log_error('keyframes', exc)
                failure = exc
            with self.keyframe_cond:
                if self.keyframes.get(item['file']) is item:
                    del self.keyframes[item['file']]
                    item['attempts'] += 1
                    if getattr(failure, 'status', None) in (404, 405):   # 旧版看板：未知地址的 POST 返回 405
                        self.keyframe_skip = item['cycle']
                        self.keyframes.clear()
                    elif failure is not None and item['attempts'] < KEYFRAME_ATTEMPTS:
                        self.keyframes[item['file']] = item
            if failure is not None:
                self.stop_event.wait(self.tuning['retryS'])

    def start(self):
        """启动五条上报线程（重复调用不会重复起线程）；线程都是守护线程，不阻住进程退出。"""
        if self.threads:
            return
        for name, target in (('status', self._status_loop), ('events', self._event_loop),
                             ('cycles', self._cycle_loop), ('preview', self._preview_loop),
                             ('keyframes', self._keyframe_loop)):
            thread = threading.Thread(target=target, name=f'uplink-{self.station_id}-{name}', daemon=True)
            self.threads.append(thread)
            thread.start()

    def close(self):
        """停上报：置停止位、唤醒在等预览与关键帧的线程，每条线程最多等 2 秒。"""
        self.stop_event.set()
        for cond in (self.jpeg_cond, self.keyframe_cond):
            with cond:
                cond.notify_all()
        for thread in self.threads:
            thread.join(timeout=2)


class EdgeUplink:
    """整机上所有工位的上报入口：按工位挂 sink、统一启停。

    参数：board_url 看板地址（必须以 http:// 或 https:// 开头）；cycle_store 轮记录存储；
    token 访问令牌；poster HTTP 发送函数；settings 进程级运行参数。
    异常：board_url 协议不对时构造即抛 ValueError——地址错在这里暴露，而不是等到上报失败。
    """

    def __init__(self, board_url, cycle_store, token=None, poster=post, settings=None):
        if not str(board_url or '').startswith(('http://', 'https://')):
            raise ValueError('--board-url 必须以 http:// 或 https:// 开头')
        self.board_url, self.cycle_store, self.token, self.poster = board_url, cycle_store, token, poster
        self.settings = settings or SETTINGS
        self.stations = {}

    def attach(self, station_id, hub, status_provider, on_board_reply=None):
        """给一个工位挂上报：首次挂载时造 StationUplink 并注册为 hub 的 sink，重复挂返回原对象。

        参数：station_id 工位；hub 该工位的事件总线；status_provider 无参状态函数；
        on_board_reply 可选回调，收到看板心跳响应里的显示偏好时调用。
        返回：该工位的 StationUplink（此时线程尚未启动，需要 start()）。
        """
        if station_id not in self.stations:
            uplink = StationUplink(station_id, self.board_url, self.cycle_store, status_provider,
                                   self.token, self.poster, settings=self.settings, on_board_reply=on_board_reply)
            self.stations[station_id] = uplink
            hub.add_sink(uplink)
        return self.stations[station_id]

    def start(self):
        """启动所有已挂载工位的上报线程。"""
        for uplink in self.stations.values():
            uplink.start()

    def close(self):
        """停止所有工位的上报线程。"""
        for uplink in self.stations.values():
            uplink.close()
