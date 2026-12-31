"""USB（UVC）视频源：配置校验、V4L2 打开参数、取流线程与数据源分派。

不连真实摄像头：打开函数与 OpenCV 句柄都用替身，夹具是合成配置，不读任何真实设备。
"""
import time
import unittest
from unittest import mock

import numpy as np

from video import camera as video_source
from video import stations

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

    def test_open_camera_dispatches_usb(self):
        """open_camera 见到 kind=usb 就造 UsbSource，不碰录像登记表。"""
        with mock.patch.object(video_source, 'UsbSource') as factory:
            result = video_source.open_camera(STATION, '/tmp/data')
            factory.assert_called_once_with(STATION)
            self.assertIs(result, factory.return_value)


class DecoderChoiceTest(unittest.TestCase):
    """GStreamer 管线拼装与解码方式选择：H.265 用 rtph265depay+nvv4l2decoder，软解用 avdec_h264。"""

    def test_pipeline_and_decoder_choice(self):
        pipeline = video_source.gst_pipeline('rtsp://u:p@10.0.0.2:554/Streaming/Channels/101', 'h265')
        self.assertIn('rtph265depay ! h265parse ! nvv4l2decoder', pipeline)
        self.assertIn('appsink drop=true max-buffers=1', pipeline)
        self.assertIn('avdec_h264', video_source.gst_pipeline('rtsp://x', hardware=False))
        with self.assertRaises(ValueError):
            video_source.gst_pipeline('rtsp://x', 'mjpeg')
        self.assertEqual(video_source.choose_decoder({}, True, True), 'gstreamer-nv')
        self.assertEqual(video_source.choose_decoder({}, True, False), 'ffmpeg')
        self.assertEqual(video_source.choose_decoder({'decoder': 'ffmpeg'}, True, True), 'ffmpeg')
        with self.assertRaises(ValueError):
            video_source.choose_decoder({'decoder': 'gstreamer-nv'}, False, True)


class DisconnectLoggingTest(unittest.TestCase):
    """相机断连/恢复日志：同类断连按 warn_repeat_s 限频，恢复只记一次 info。"""

    def test_camera_disconnect_rate_limited_and_restored(self):
        now = [100.0]
        station = {**STATION, 'runtime': {'reconnectS': 60}}
        source = video_source.UsbSource(station, opener=lambda _source: (ClosedCap(), 'v4l2'),
                                        clock=lambda: now[0])
        self.addCleanup(source.close)
        self.assertTrue(wait_until(lambda: source._last_warn_error is not None))
        source.warn_repeat_s = 60.0
        source._disconnected, source._last_warn_at, source._last_warn_error = False, -1e9, None

        with self.assertLogs('video.camera', level='INFO') as captured:
            source._log_disconnected('未发现相机')
            now[0] = 110.0
            source._log_disconnected('未发现相机')   # 10s < 60s：限频抑制
            now[0] = 165.0
            source._log_disconnected('未发现相机')   # 65s >= 60s：再次告警
            source.decoder = 'mvs'
            source._log_restored()
            source._log_restored()                   # 已恢复：不再重复写
        warns = [m for m in captured.output if 'WARNING' in m]
        infos = [m for m in captured.output if 'INFO' in m]
        self.assertEqual(len(warns), 2)
        self.assertEqual(len(infos), 1)
        self.assertIn('恢复正常', infos[0])


if __name__ == '__main__':
    unittest.main()
