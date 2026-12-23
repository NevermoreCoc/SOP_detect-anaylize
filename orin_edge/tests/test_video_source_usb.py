"""USB（UVC）视频源：配置校验、V4L2 打开参数、取流线程与数据源分派。

不连真实摄像头：打开函数与 OpenCV 句柄都用替身，夹具是合成配置，不读任何真实设备。
"""
import time
import unittest
from unittest import mock

import numpy as np

from edge.capture import video_source
from edge.station import stations

STATION = {'id': 'station40', 'source': {'kind': 'usb', 'device': 0}, 'runtime': {'reconnectS': 0.02}}


class FakeCap:
    """假的摄像头句柄：按顺序交出几帧，读空后 read() 返回 False。"""

    def __init__(self, frames):
        self.frames, self.released = list(frames), False

    def isOpened(self):
        return True

    def read(self):
        if self.frames:
            return True, self.frames.pop(0)
        return False, None

    def release(self):
        self.released = True


class ClosedCap:
    """打不开的句柄：isOpened() 为 False，用来验证重连状态。"""

    def isOpened(self):
        return False

    def release(self):
        pass


def wait_until(predicate, timeout=2.0):
    """轮询等条件成立（最多 timeout 秒），避免测试里写死 sleep 时长。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class UsbSourceConfigTest(unittest.TestCase):
    """source_errors 对 usb 段的校验：设备号必填，分辨率/帧率/像素格式合法。"""

    def test_valid_usb_source_passes(self):
        """序号或 /dev/videoN 两种设备写法都合法；可选参数省略也合法。"""
        self.assertEqual(stations.source_errors({'kind': 'usb', 'device': 0}), [])
        self.assertEqual(stations.source_errors({'kind': 'usb', 'device': '/dev/video2'}), [])
        self.assertEqual(stations.source_errors({'kind': 'usb', 'device': 1, 'width': 1280,
                                                 'height': 720, 'fps': 30, 'fourcc': 'MJPG'}), [])

    def test_missing_or_bad_device_rejected(self):
        """没给设备、负数序号、不带 /dev/ 的路径都拒绝——不猜一个默认摄像头。"""
        self.assertTrue(stations.source_errors({'kind': 'usb'}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': -1}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': 'video0'}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': True}))

    def test_bad_capture_params_rejected(self):
        """分辨率、帧率必须是正整数；fourcc 必须是 4 个字符。"""
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': 0, 'width': 0}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': 0, 'height': '720'}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': 0, 'fps': 0}))
        self.assertTrue(stations.source_errors({'kind': 'usb', 'device': 0, 'fourcc': 'MJ'}))


class OpenUsbTest(unittest.TestCase):
    """open_usb：走 CAP_V4L2，按配置设置像素格式与分辨率，没配的不乱设。"""

    def test_sets_configured_capture_properties(self):
        source = {'kind': 'usb', 'device': 0, 'width': 1280, 'height': 720, 'fps': 30, 'fourcc': 'MJPG'}
        with mock.patch.object(video_source.cv2, 'VideoCapture') as capture, \
                mock.patch.object(video_source.cv2, 'VideoWriter_fourcc', return_value=1234):
            capture.return_value.isOpened.return_value = True
            cap, decoder = video_source.open_usb(source)
            self.assertIs(cap, capture.return_value)
            self.assertEqual(decoder, 'v4l2')
            capture.assert_called_once_with(0, video_source.cv2.CAP_V4L2)
            cap.set.assert_any_call(video_source.cv2.CAP_PROP_FOURCC, 1234)
            cap.set.assert_any_call(video_source.cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set.assert_any_call(video_source.cv2.CAP_PROP_FRAME_HEIGHT, 720)
            cap.set.assert_any_call(video_source.cv2.CAP_PROP_FPS, 30)

    def test_leaves_properties_at_camera_default_when_not_configured(self):
        """只给 device 时不调用 set，用相机默认格式，不替用户猜分辨率。"""
        with mock.patch.object(video_source.cv2, 'VideoCapture') as capture:
            capture.return_value.isOpened.return_value = True
            cap, _ = video_source.open_usb({'kind': 'usb', 'device': '/dev/video2'})
            capture.assert_called_once_with('/dev/video2', video_source.cv2.CAP_V4L2)
            cap.set.assert_not_called()


class UsbSourceTest(unittest.TestCase):
    """UsbSource：取流线程把帧写进 LatestFrame；打不开进入 reconnecting，close 释放句柄。"""

    def test_streams_frames_into_latest(self):
        frames = [np.full((24, 32, 3), k * 60, np.uint8) for k in range(3)]
        cap = FakeCap(frames)
        source = video_source.UsbSource(STATION, opener=lambda _source: (cap, 'v4l2'))
        got = source.frame_at_or_after(0.0, timeout=2.0)
        self.assertIsNotNone(got)
        frame, t = got
        self.assertEqual(frame.shape, (24, 32, 3))
        self.assertGreaterEqual(t, 0.0)
        self.assertTrue(wait_until(lambda: source.frames >= 3))
        self.assertEqual(source.size, (32, 24))
        self.assertEqual(source.describe()['kind'], 'usb')
        self.assertEqual(source.describe()['device'], 0)
        source.close()
        self.assertTrue(cap.released)

    def test_unopenable_device_reports_reconnecting(self):
        source = video_source.UsbSource(STATION, opener=lambda _source: (ClosedCap(), 'v4l2'))
        self.assertTrue(wait_until(lambda: source.state == 'reconnecting'))
        self.assertEqual(source.error, '无法打开 USB 摄像头')
        source.close()

    def test_open_source_dispatches_usb(self):
        """open_source 见到 kind=usb 就造 UsbSource，不碰录像登记表。"""
        with mock.patch.object(video_source, 'UsbSource') as factory:
            result = video_source.open_source(STATION, '/tmp/data', {'videos': []}, '/tmp')
            factory.assert_called_once_with(STATION)
            self.assertIs(result, factory.return_value)


class RecordSourceTest(unittest.TestCase):
    """USB 源与 RTSP 一样算实拍（live），只有录像回放记 replay。"""

    def test_usb_is_recorded_as_live(self):
        from edge.runtime.live import StationRuntime
        station = {'id': 'demo', 'source': {'kind': 'usb', 'device': 0}, 'runtime': {}}
        runtime = StationRuntime(station, {}, {'sources': [{'id': 'cam'}]}, [],
                                 lambda: None, lambda: None, None, None)
        self.assertEqual(runtime.record_source(), 'live')


if __name__ == '__main__':
    unittest.main()
