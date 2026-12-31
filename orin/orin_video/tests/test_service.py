"""视频流服务管理：相机源建 worker、配置变化重建、切换成录像源时释放相机。"""
import threading
import time
import unittest
from pathlib import Path
import json
import tempfile
import shutil

import numpy as np

from video import stations
from video.camera import LatestFrame
from video.service import VideoService


class FakeCamera:
    """替身相机：按固定节奏往 LatestFrame 写帧，接口与 video.camera.CameraSource 一致。"""

    def __init__(self, station, data_root):
        self.station, self.frames = station, 0
        self.latest, self.stop_event = LatestFrame(), threading.Event()
        self.state, self.error, self.size, self.realtime = 'streaming', None, (16, 12), True
        self.recorder, self.recording_error = None, None
        self.last_progress = time.monotonic()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            self.frames += 1
            self.latest.put(np.zeros((12, 16, 3), np.uint8), self.frames * 0.1, self.frames)
            self.stop_event.wait(0.02)

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        return self.latest.at_or_after(t_min, timeout, frame_min)

    def wall_time(self, t):
        return 1000.0 + t

    def describe(self):
        return {'kind': 'usb', 'state': self.state, 'error': None, 'size': self.size,
                'frames': self.frames, 'recording': None}

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=2)


class VideoServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'config'
        folder = self.configs / 'pushed' / 'stations'
        folder.mkdir(parents=True)
        self.write_station({'kind': 'usb', 'device': 0})
        self.service = VideoService(self.configs, self.tmp / 'stations', settings={'uplink': {'previewTimeoutS': 1.0}},
                                    camera_factory=FakeCamera)

    def tearDown(self):
        self.service.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_station(self, source, recording=None):
        station = {'schemaVersion': 'sop.station.v1', 'id': 'station40', 'name': '测试工位', 'source': source,
                   'runtime': {'previewFps': 30, 'previewWidth': 320, 'reconnectS': 1.0}}
        if recording is not None:
            station['recording'] = recording
        (self.configs / 'pushed' / 'stations' / 'station40.json').write_text(
            json.dumps(station, ensure_ascii=False), encoding='utf-8')

    def wait_frame(self, service, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                got = service.worker('station40').hub.latest(after=0, timeout=0.1)
            except (KeyError, ValueError):
                got = None
            if got:
                return got
        self.fail('视频流没有产出画面')

    def test_starts_camera_worker_and_serves_frames(self):
        self.service._ensure('station40')
        got = self.wait_frame(self.service)
        self.assertEqual(got[1], 1)
        status = self.service.status('station40')
        self.assertEqual(status['source']['kind'], 'usb')
        self.assertEqual(status['source']['state'], 'streaming')

    def test_rebuilds_worker_when_source_changes(self):
        self.service._ensure('station40')
        self.wait_frame(self.service)
        first = self.service.worker('station40')
        self.write_station({'kind': 'usb', 'device': 1})
        self.service._ensure('station40')
        second = self.service.worker('station40')
        self.assertIsNot(first, second)
        self.assertFalse(first.thread.is_alive())

    def test_releases_camera_for_file_replay_source(self):
        self.service._ensure('station40')
        self.wait_frame(self.service)
        worker = self.service.worker('station40')
        self.write_station({'kind': 'file', 'video': 'a' * 64})
        self.service._ensure('station40')
        self.assertFalse(worker.thread.is_alive())
        self.assertEqual(self.service.status('station40')['source']['state'], 'disabled')
        with self.assertRaises(ValueError):
            self.service.worker('station40')

    def crash_first_camera(self):
        """让第一台替身相机在取帧时抛异常，模拟推流线程崩掉；之后创建的都是正常相机。"""
        created = []

        def factory(station, data_root):
            camera = FakeCamera(station, data_root)
            if not created:
                def explode(*args, **kwargs):
                    raise RuntimeError('推流炸了')
                camera.frame_at_or_after = explode
            created.append(camera)
            return camera

        self.service.camera_factory = factory
        self.service.crash_retry_s = 0.05

    def test_records_reason_when_stream_thread_crashes(self):
        self.crash_first_camera()
        self.service._ensure('station40')
        first = self.service.worker('station40')
        deadline = time.monotonic() + 3
        while first.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(first.thread.is_alive())
        self.service._ensure('station40')
        status = self.service.status('station40')
        self.assertIn('RuntimeError: 推流炸了', status['error'])
        self.assertEqual(status['source']['state'], 'starting')

    def test_rebuilds_crashed_worker_after_cooldown_and_clears_error(self):
        self.crash_first_camera()
        self.service._ensure('station40')
        first = self.service.worker('station40')
        deadline = time.monotonic() + 3
        while first.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.service._ensure('station40')          # 发现线程已死：摘掉 worker 并记下原因
        self.assertNotIn('station40', self.service.workers)
        self.service._ensure('station40')          # 冷却期内不再重建
        self.assertNotIn('station40', self.service.workers)
        time.sleep(0.06)
        self.service._ensure('station40')          # 冷却结束后重建
        second = self.service.worker('station40')
        self.assertIsNot(first, second)
        self.wait_frame(self.service)
        self.assertIsNone(self.service.status('station40')['error'])


if __name__ == '__main__':
    unittest.main()
