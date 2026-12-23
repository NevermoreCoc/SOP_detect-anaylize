"""systemd 看门狗与就绪通知（纯标准库实现 NOTIFY_SOCKET 数据报，不引入第三方依赖）。

只在配置了环境变量 NOTIFY_SOCKET 时生效（systemd 服务下发）；开发机或未启用时所有通知静默
返回 False，不会影响进程正常启动与测试。
"""
import logging
import os
import socket
import threading
import time

log = logging.getLogger('edge.runtime.watchdog')


def sd_notify(message, socket_path=None):
    """向 systemd NOTIFY_SOCKET 发送一条通知（如 READY=1、WATCHDOG=1、STOPPING=1）。"""
    addr = socket_path if socket_path is not None else os.environ.get('NOTIFY_SOCKET')
    if not addr or not hasattr(socket, 'AF_UNIX'):
        return False
    target = '\0' + addr[1:] if addr.startswith('@') else addr
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode('utf-8'), target)
        return True
    except OSError as exc:
        log.warning('发送 sd_notify(%s) 失败：%s', message, exc)
        return False


def watchdog_interval_s(env=None, max_interval_s=20.0):
    """按 WATCHDOG_USEC 计算喂狗间隔（约 1/3 超时，上限 max_interval_s）；未配置返回 None。"""
    source = os.environ if env is None else env
    raw = source.get('WATCHDOG_USEC')
    if not raw:
        return None
    try:
        usec = int(raw)
    except ValueError:
        return None
    if usec <= 0:
        return None
    return max(1.0, min(float(max_interval_s), (usec / 1_000_000.0) / 3.0))


class ServiceWatchdog:
    """后台喂狗线程：同时检查 asyncio 事件循环与业务健康状态，全部有进展才发 WATCHDOG=1。"""

    def __init__(self, health_check, interval_s=None, notifier=sd_notify, clock=time.monotonic,
                 loop=None, env=None):
        self.health_check = health_check
        self.interval_s = watchdog_interval_s(env) if interval_s is None else interval_s
        self.notifier = notifier
        self.clock = clock
        self.loop = loop
        self.stop_event = threading.Event()
        self.thread = None
        self._last_pause_reason = None

    def probe_event_loop(self, timeout_s=5.0):
        """向 uvicorn/FastAPI 的事件循环投递一次空回调，确认没有被同步阻塞卡死。"""
        if self.loop is None:
            return True, 'ok'
        done = threading.Event()
        try:
            self.loop.call_soon_threadsafe(done.set)
        except RuntimeError as exc:
            return False, f'事件循环不可用：{exc}'
        if not done.wait(timeout_s):
            return False, f'事件循环超过 {timeout_s:.0f}s 未响应'
        return True, 'ok'

    def beat_once(self):
        """执行一轮健康检查：全部通过才喂狗；否则暂停喂狗并在原因变化时记 warning。"""
        ok, reason = self.probe_event_loop()
        if ok:
            ok, reason = self.health_check()
        if ok:
            if self._last_pause_reason is not None:
                log.info('看门狗恢复正常喂狗（此前原因：%s）', self._last_pause_reason)
                self._last_pause_reason = None
            self.notifier('WATCHDOG=1')
            return True
        if reason != self._last_pause_reason:
            log.warning('看门狗暂停喂狗：%s', reason)
            self._last_pause_reason = reason
        return False

    def notify_ready(self):
        return self.notifier('READY=1')

    def notify_stopping(self):
        return self.notifier('STOPPING=1')

    def _run(self):
        while not self.stop_event.is_set():
            self.beat_once()
            self.stop_event.wait(self.interval_s)

    def start(self):
        if not self.interval_s or self.interval_s <= 0:
            return False
        if self.thread is not None and self.thread.is_alive():
            return True
        self.thread = threading.Thread(target=self._run, name='service-watchdog', daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.stop_event.set()
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=2)
