"""systemd 看门狗（B7）：NOTIFY_SOCKET 数据报、间隔计算与死锁/正常重连区分。"""
import asyncio
import os
import shutil
import socket
import tempfile
import unittest
from pathlib import Path

from edge.runtime import watchdog


class WatchdogUnitTest(unittest.TestCase):
    """看门狗核心逻辑（不依赖真实 systemd）。"""

    def test_interval_parsing(self):
        """按 WATCHDOG_USEC 的 1/3 计算喂狗间隔并限制上限，非法或未设置返回 None。"""
        self.assertIsNone(watchdog.watchdog_interval_s({}))
        self.assertIsNone(watchdog.watchdog_interval_s({'WATCHDOG_USEC': '0'}))
        self.assertIsNone(watchdog.watchdog_interval_s({'WATCHDOG_USEC': 'bad'}))
        self.assertAlmostEqual(watchdog.watchdog_interval_s({'WATCHDOG_USEC': '120000000'}), 20.0)
        self.assertAlmostEqual(watchdog.watchdog_interval_s({'WATCHDOG_USEC': '15000000'}), 5.0)
        self.assertAlmostEqual(watchdog.watchdog_interval_s({'WATCHDOG_USEC': '1000000'}), 1.0)

    def test_sd_notify_noop_when_unset_and_sends_unix_dgram(self):
        """未设 NOTIFY_SOCKET 时返回 False；支持 AF_UNIX 时能真正收到数据报。"""
        self.assertFalse(watchdog.sd_notify('READY=1', socket_path=''))
        if not hasattr(socket, 'AF_UNIX'):
            return
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp))
        sock_path = str(tmp / 'notify.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
            try:
                server.bind(sock_path)
            except OSError:
                self.skipTest('当前环境不允许绑定 AF_UNIX 套接字')
            server.settimeout(1.0)
            self.assertTrue(watchdog.sd_notify('WATCHDOG=1', socket_path=sock_path))
            self.assertEqual(server.recv(64), b'WATCHDOG=1')

    def test_beat_feeds_when_healthy_and_pauses_on_stall(self):
        """健康时发 WATCHDOG=1；健康检查失败时不喂狗且只记一次 warning，恢复后记 info。"""
        sent = []
        healthy = [True, 'ok']
        wd = watchdog.ServiceWatchdog(lambda: tuple(healthy), interval_s=10.0,
                                      notifier=lambda msg: sent.append(msg) or True)
        self.assertTrue(wd.beat_once())
        self.assertEqual(sent, ['WATCHDOG=1'])

        healthy[:] = [False, '工位 station40 卡住']
        with self.assertLogs('edge.runtime.watchdog', level='WARNING') as captured:
            self.assertFalse(wd.beat_once())
            self.assertFalse(wd.beat_once())
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(captured.output), 1)

        healthy[:] = [True, 'ok']
        with self.assertLogs('edge.runtime.watchdog', level='INFO') as recovered:
            self.assertTrue(wd.beat_once())
        self.assertEqual(sent, ['WATCHDOG=1', 'WATCHDOG=1'])
        self.assertIn('恢复正常喂狗', recovered.output[0])

    def test_blocked_event_loop_pauses_watchdog(self):
        """事件循环被同步阻塞或关闭时，不喂狗。"""
        class StuckLoop:
            def call_soon_threadsafe(self, cb):
                pass   # 故意不调度回调，模拟事件循环卡死

        sent = []
        wd = watchdog.ServiceWatchdog(lambda: (True, 'ok'), interval_s=10.0,
                                      notifier=lambda msg: sent.append(msg) or True, loop=StuckLoop())
        ok, reason = wd.probe_event_loop(timeout_s=0.05)
        self.assertFalse(ok)
        self.assertIn('未响应', reason)
        self.assertEqual(sent, [])

    def test_ready_and_stopping_notifications(self):
        sent = []
        wd = watchdog.ServiceWatchdog(lambda: (True, 'ok'), interval_s=None,
                                      notifier=lambda msg: sent.append(msg) or True)
        self.assertTrue(wd.notify_ready())
        self.assertTrue(wd.notify_stopping())
        self.assertEqual(sent, ['READY=1', 'STOPPING=1'])


class WatchdogIntegrationTest(unittest.TestCase):
    """LiveManager 进展检查与 FastAPI lifespan 集成。"""

    def test_reconnecting_camera_is_healthy_and_stall_is_detected(self):
        """相机断线重连中算有进展（不误杀）；运行时或取流线程卡死超限则报不健康。"""
        from fastapi.testclient import TestClient
        from edge.tools import config as core_config
        from edge.main import create_edge_app
        from edge.records.cycles import CycleStore
        from edge.capture import video_source
        from edge.runtime import live
        from edge.runtime.events import EventHub
        from edge.station import stations

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp))
        station = stations.load('station40')
        recipe, binding = stations.published(station, core_config.CONFIG_ROOT)
        now = [100.0]

        class ClosedCap:
            error = '未发现相机'

            def isOpened(self):
                return False

            def release(self):
                pass

        cam = video_source.UsbSource({**station, 'runtime': {**station['runtime'], 'reconnectS': 60.0}},
                                     opener=lambda _s: (ClosedCap(), 'fake'), clock=lambda: now[0])
        self.addCleanup(cam.close)
        deadline = __import__('time').monotonic() + 2
        while cam.state != 'reconnecting' and __import__('time').monotonic() < deadline:
            __import__('time').sleep(0.01)
        rt = live.StationRuntime(
            station, recipe, binding, core_config.load_library(core_config.CONFIG_ROOT)['atoms'],
            source_factory=lambda: cam, facts_factory=lambda: None,
            cycle_store=CycleStore(tmp), hub=EventHub(), clock=lambda: now[0],
        )
        rt.source = cam
        rt.state = 'running'
        mgr = live.LiveManager(CycleStore(tmp), core_config.CONFIG_ROOT, tmp, None, tmp,
                               lambda: core_config.load_library(core_config.CONFIG_ROOT)['atoms'])
        mgr.runtimes['station40'] = rt

        self.assertEqual(mgr.watchdog_health(max_stall_s=60.0), (True, 'ok'))

        now[0] = 200.0   # 模拟两线程都 100s 未推进 last_progress
        ok, reason = mgr.watchdog_health(max_stall_s=60.0)
        self.assertFalse(ok)
        self.assertIn('无进展', reason)

        rt.last_progress = 200.0   # 运行时未卡，但取流线程卡死
        ok, reason = mgr.watchdog_health(max_stall_s=60.0)
        self.assertFalse(ok)
        self.assertIn('取流线程', reason)

        app = create_edge_app(data=tmp, configs=core_config.CONFIG_ROOT, autostart=())
        with TestClient(app) as client:
            self.assertEqual(client.get('/api/edge/version').status_code, 200)
            self.assertIsNotNone(app.state.watchdog)


if __name__ == '__main__':
    unittest.main()
