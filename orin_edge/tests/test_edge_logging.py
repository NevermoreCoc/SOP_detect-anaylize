"""远程排障日志（B10）：相机断连与恢复、看板上报失败与恢复、采样率偏低的限频告警。

使用合成时钟、替身视频源与替身 HTTP poster，不连真相机、不发网络请求。
"""
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from edge.tools import config as core_config
from edge.records.cycles import CycleStore
from edge.reporting.uplink import StationUplink
from edge.capture import video_source
from edge.runtime import live
from edge.runtime.events import EventHub
from edge.station import stations


class EdgeLoggingTest(unittest.TestCase):
    """状态变化与限频日志测试。"""

    def test_camera_disconnect_rate_limited_and_restored(self):
        """相机连续断连只在首次与超限频间隔时打 warning，恢复时打 info。"""
        now = [100.0]
        attempts = [0]

        class Cap:
            def __init__(self, opened, error=None):
                self._opened, self.error = opened, error

            def isOpened(self):
                return self._opened

            def read(self):
                return False, None

            def release(self):
                pass

        def opener(_source):
            attempts[0] += 1
            return Cap(False, '未发现相机'), 'fake'

        station = {'id': 'station40', 'source': {'kind': 'usb', 'device': 0}, 'runtime': {'reconnectS': 60}}
        cam = video_source.UsbSource(station, opener=opener, clock=lambda: now[0])
        self.addCleanup(cam.close)
        deadline = time.monotonic() + 2
        while attempts[0] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        cam.warn_repeat_s = 60.0
        cam._disconnected = False
        cam._last_warn_at = -1e9
        cam._last_warn_error = None

        with self.assertLogs('edge.capture.video_source', level='INFO') as captured:
            cam._log_disconnected('未发现相机')
            now[0] = 110.0
            cam._log_disconnected('未发现相机')   # 10s < 60s：限频抑制
            now[0] = 165.0
            cam._log_disconnected('未发现相机')   # 65s >= 60s：再次告警
            cam.decoder = 'mvs'
            cam._log_restored()
            cam._log_restored()                   # 已恢复：不再重复写
        warns = [m for m in captured.output if 'WARNING' in m]
        infos = [m for m in captured.output if 'INFO' in m]
        self.assertEqual(len(warns), 2)
        self.assertEqual(len(infos), 1)
        self.assertIn('恢复正常', infos[0])

    def test_uplink_failure_rate_limited_and_restored(self):
        """看板上报连续失败按限频只写一次 warning，成功后写一条 info 恢复。"""
        now = [10.0]
        uplink = StationUplink('station40', 'http://board:8766', None, lambda: {},
                               poster=lambda *a, **kw: {}, clock=lambda: now[0], warn_repeat_s=60.0)
        with self.assertLogs('edge.reporting.uplink', level='INFO') as captured:
            uplink._log_error('status', ValueError('连接超时'))
            now[0] = 20.0
            uplink._log_error('status', ValueError('连接超时'))
            uplink._log_error('status', ValueError('连接超时'))
            now[0] = 75.0
            uplink._log_error('status', ValueError('连接超时'))
            uplink._log_ok('status')
            uplink._log_ok('status')
        warns = [m for m in captured.output if 'WARNING' in m]
        infos = [m for m in captured.output if 'INFO' in m]
        self.assertEqual(len(warns), 2)
        self.assertIn('连续 1 次', warns[0])
        self.assertIn('连续 4 次', warns[1])
        self.assertEqual(len(infos), 1)
        self.assertIn('此前连续失败 4 次', infos[0])

    def test_sampling_rate_low_warning_and_camera_disconnect_suppression(self):
        """实际采样率低于设定 60% 时限频告警，相机断线期间不误报，恢复后写 info。"""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp))
        station = stations.load('station40')
        recipe, binding = stations.published(station, core_config.CONFIG_ROOT)
        now = [10.0]

        class DummySource:
            state = 'streaming'

        rt = live.StationRuntime(
            station, recipe, binding, core_config.load_library(core_config.CONFIG_ROOT)['atoms'],
            source_factory=lambda: DummySource(), facts_factory=lambda: None,
            cycle_store=CycleStore(tmp), hub=EventHub(), clock=lambda: now[0],
        )
        rt.source = DummySource()
        with self.assertLogs('edge.runtime.station_runtime', level='INFO') as captured:
            rt._check_sampling_rate(3.0, 10.0)   # 3 < 6 -> 告警
            now[0] = 20.0
            rt._check_sampling_rate(3.5, 10.0)   # 限频跳过
            rt.source.state = 'reconnecting'
            now[0] = 100.0
            rt._check_sampling_rate(0.0, 10.0)   # 相机断线不误报
            rt.source.state = 'streaming'
            rt._check_sampling_rate(9.5, 10.0)   # 恢复正常
        warns = [m for m in captured.output if 'WARNING' in m]
        infos = [m for m in captured.output if 'INFO' in m]
        self.assertEqual(len(warns), 1)
        self.assertIn('采样率明显低于设定值', warns[0])
        self.assertEqual(len(infos), 1)
        self.assertIn('采样率恢复正常', infos[0])


if __name__ == '__main__':
    unittest.main()
