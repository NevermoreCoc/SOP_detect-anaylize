"""事件总线：线程安全地把运行事件与预览帧分发给本机页面和上报方。

职责与位置：运行时（edge/runtime/station_runtime.py）只往这里 publish / put_jpeg；本机 SSE、WebSocket
与看板上报（edge/reporting/uplink.py）各自订阅，订阅方不反过来影响运行时。
边界：只做分发——不做判定、不落盘、不解释业务含义，事件结构由发布方定义。
线程模型：publish / put_jpeg 可能来自取流、采样、控制等多个线程，而 SSE 订阅者活在
asyncio 事件循环里；跨线程投递走 loop.call_soon_threadsafe，页面慢了就丢最旧的事件，
绝不阻塞运行时线程。
"""
import asyncio
import threading


class EventHub:
    """单个工位的事件汇聚点：SSE / WebSocket 监听者用 asyncio 队列，上报方用同步 sink。

    参数：size 每个监听者队列的容量，满了丢最旧一条，保证慢页面不拖慢运行时。
    两条流分开：事件是结构化字典（state / step_done / issue / cycle_closed …），预览是
    JPEG 字节，只保留最新一张，旧帧直接覆盖。
    """

    def __init__(self, size=200):
        self.listeners, self.sinks, self.lock = set(), [], threading.Lock()
        self.size, self.last_state = size, None
        self.jpeg, self.jpeg_seq, self.jpeg_cond = None, 0, threading.Condition()

    def subscribe(self):
        """登记一个本机监听者，返回 (事件循环, 队列) 供之后注销。

        必须在有运行中事件循环的协程里调用（用 asyncio.get_running_loop）。
        """
        queue = asyncio.Queue(self.size)
        entry = (asyncio.get_running_loop(), queue)
        with self.lock:
            self.listeners.add(entry)
        return entry

    def unsubscribe(self, entry):
        """注销监听者；页面断开或事件循环已关闭时调用。"""
        with self.lock:
            self.listeners.discard(entry)

    def add_sink(self, sink):
        """挂一个同步 sink（如看板上报对象）；重复挂同一个对象只算一次。

        sink 的 on_event / on_jpeg / on_keyframe 会在发布线程里被直接调用，所以实现必须非阻塞；
        on_keyframe 可以不实现。
        """
        with self.lock:
            if sink not in self.sinks:
                self.sinks.append(sink)

    def publish(self, event):
        """发布一条事件：先记最新 state 快照，再跨线程投给监听者，最后同步交给各 sink。"""
        if event['type'] == 'state':
            self.last_state = event
        with self.lock:
            listeners = list(self.listeners)
            sinks = list(self.sinks)
        for loop, queue in listeners:
            try:
                loop.call_soon_threadsafe(self._offer, queue, event)
            except RuntimeError:   # 监听者的事件循环已关闭，顺手清掉
                self.unsubscribe((loop, queue))
        for sink in sinks:
            sink.on_event(event)

    @staticmethod
    def _offer(queue, event):
        """把事件放进监听者队列；满了丢最旧一条——看板要看的是当下，不是历史积压。"""
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)

    def put_jpeg(self, data):
        """更新最新预览帧并唤醒等待者，同时交给各 sink 上报；预览允许丢帧，只留最新一张。"""
        with self.jpeg_cond:
            self.jpeg, self.jpeg_seq = data, self.jpeg_seq + 1
            self.jpeg_cond.notify_all()
        with self.lock:
            sinks = list(self.sinks)
        for sink in sinks:
            sink.on_jpeg(data)

    def put_keyframe(self, item):
        """把轮进行中刚挑出的一张关键帧交给实现了 on_keyframe 的 sink；本机页面不收。

        参数：item 为 {'cycle': 轮标识, 'file': 文件名, 't': 流内秒数, 'data': JPEG 字节}。
        """
        with self.lock:
            sinks = list(self.sinks)
        for sink in sinks:
            if hasattr(sink, 'on_keyframe'):
                sink.on_keyframe(item)
