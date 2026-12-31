"""检测服务的视频源：相机源从视频流服务长轮询取帧，取不到时进入重连而不是崩溃。

用替身 opener 返回合成 JPEG 与帧头（X-Frame-No / X-Frame-Time / X-Wall-Time），
不连真实视频流服务，也不打开真实相机。
"""
import json
import time
import unittest

import cv2
import numpy as np

from edge.capture import video_source

STATION = {'id': 'station40', 'source': {'kind': 'mvs', 'serial': 'SN-1'}, 'runtime': {'reconnectS': 0.02}}


def jpeg(value=7, width=32, height=24):
    """合成一张纯色 JPEG，当作视频流服务返回的画面。"""
    ok, buffer = cv2.imencode('.jpg', np.full((height, width, 3), value, np.uint8))
    return buffer.tobytes()


class FakeResponse:
    """替身 HTTP 响应：带状态码、帧头与可 read 的字节。"""

    def __init__(self, body, headers=None, status=200):
        self.body, self.headers, self.status = body, headers or {}, status

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeService:
    """替身视频流服务：按请求的 after 帧号返回下一帧与本工位状态。"""

    def __init__(self):
        self.calls, self.frames = [], 0
        self.available = True

    def __call__(self, request, timeout=None):
        self.calls.append(request.full_url)
        if not self.available:
            raise OSError('连接被拒绝')
        if request.full_url.endswith('/frame.jpg') or '/frame.jpg?' in request.full_url:
            self.frames += 1
            return FakeResponse(jpeg(7 + self.frames), {
                'X-Frame-No': str(self.frames), 'X-Frame-Time': f'{self.frames * 0.1:.3f}',
                'X-Wall-Time': f'{1000.0 + self.frames * 0.1:.3f}'})
        return FakeResponse(json.dumps({'source': {'state': 'streaming',
                                                   'recording': {'state': 'recording', 'error': None}}}).encode())


class ServiceSourceTest(unittest.TestCase):
    """ServiceSource：帧号与时间来自视频流服务，录像状态随 describe 上报。"""

    def test_frames_and_recording_state_come_from_video_service(self):
        service = FakeService()
        source = video_source.ServiceSource(STATION, 'http://127.0.0.1:8781', opener=service)
        got = source.frame_at_or_after(0.0, timeout=2.0, frame_min=1)
        self.assertIsNotNone(got)
        self.assertEqual(got[0].shape, (24, 32, 3))
        self.assertAlmostEqual(source.wall_time(got[1]), 1000.1, places=2)
        deadline = time.monotonic() + 2
        while source.recording_state is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(source.describe()['state'], 'streaming')
        self.assertEqual(source.describe()['recording']['state'], 'recording')
        self.assertIn('after=0', service.calls[0])
        source.close()

    def test_unreachable_service_reconnects_and_keeps_running(self):
        service = FakeService()
        service.available = False
        source = video_source.ServiceSource(STATION, 'http://127.0.0.1:8781', opener=service)
        deadline = time.monotonic() + 2
        while source.state != 'reconnecting' and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(source.state, 'reconnecting')
        self.assertIn('视频流服务不可达', source.error)
        self.assertIsNone(source.frame_at_or_after(0.0, timeout=0.05))
        service.available = True
        deadline = time.monotonic() + 2
        while source.state != 'streaming' and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(source.state, 'streaming')
        source.close()


if __name__ == '__main__':
    unittest.main()
