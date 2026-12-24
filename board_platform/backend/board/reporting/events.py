"""线程安全的事件扇出：给 SSE 与 MJPEG 用。"""
import asyncio
import threading

CYCLE_BOUNDARIES = ('cycle_started', 'cycle_closed', 'cycle_discarded')


class EventHub:
    """Fan out events to SSE listeners and keep the latest JPEG for MJPEG viewers."""

    def __init__(self, size=200):
        self.listeners, self.lock = set(), threading.Lock()
        self.size, self.last_state = size, None
        self.jpeg, self.jpeg_seq, self.jpeg_cond = None, 0, threading.Condition()

    def subscribe(self):
        queue = asyncio.Queue(self.size)
        entry = (asyncio.get_running_loop(), queue)
        with self.lock:
            self.listeners.add(entry)
        return entry

    def unsubscribe(self, entry):
        with self.lock:
            self.listeners.discard(entry)

    def publish(self, event):
        if event['type'] == 'state':
            self.last_state = event
        elif event['type'] in CYCLE_BOUNDARIES:
            self.last_state = None   # 新打开的页面不能把已结束那一轮的进度当成现在的
        with self.lock:
            listeners = list(self.listeners)
        for loop, queue in listeners:
            try:
                loop.call_soon_threadsafe(self._offer, queue, event)
            except RuntimeError:   # listener's loop closed
                self.unsubscribe((loop, queue))

    @staticmethod
    def _offer(queue, event):
        if queue.full():
            queue.get_nowait()   # a slow page loses the oldest event, never blocks the receiver
        queue.put_nowait(event)

    def put_jpeg(self, data):
        with self.jpeg_cond:
            self.jpeg, self.jpeg_seq = data, self.jpeg_seq + 1
            self.jpeg_cond.notify_all()
