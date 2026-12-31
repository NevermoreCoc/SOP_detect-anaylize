"""帧信箱：只留最新帧、按帧号长轮询、同一帧只编码一次 JPEG。"""
import threading
import time
import unittest

import numpy as np

from video import frames


def frame(width=16, height=12, value=7):
    return np.full((height, width, 3), value, np.uint8)


class FrameHubTest(unittest.TestCase):
    def test_returns_only_newer_frames(self):
        hub = frames.FrameHub()
        hub.put(frame(), 1.0, 1000.0)
        got = hub.latest(after=0, timeout=0)
        self.assertIsNotNone(got)
        self.assertEqual(got[1], 1)
        self.assertEqual(got[2], 1.0)
        self.assertIsNone(hub.latest(after=1, timeout=0))

    def test_long_poll_wakes_up_on_new_frame(self):
        hub = frames.FrameHub()
        result = {}

        def wait():
            result['got'] = hub.latest(after=0, timeout=2.0)

        thread = threading.Thread(target=wait)
        thread.start()
        time.sleep(0.05)
        hub.put(frame(), 2.0, 2000.0)
        thread.join(timeout=2)
        self.assertIsNotNone(result.get('got'))
        self.assertEqual(result['got'][2], 2.0)

    def test_jpeg_is_encoded_once_per_frame(self):
        hub = frames.FrameHub()
        hub.put(frame(), 1.0, 1000.0)
        first = hub.jpeg(after=0, timeout=0, width=8)
        second = hub.jpeg(after=0, timeout=0, width=8)
        self.assertEqual(first[1], 1)
        self.assertTrue(first[0].startswith(b'\xff\xd8'))       # JPEG 头
        self.assertIs(first[0], second[0])                       # 同一帧命中缓存，不重复编码
        hub.put(frame(value=9), 2.0, 2000.0)
        third = hub.jpeg(after=0, timeout=0, width=8)
        self.assertEqual(third[1], 2)
        self.assertIsNot(third[0], first[0])

    def test_state_reports_frame_counter(self):
        hub = frames.FrameHub()
        self.assertEqual(hub.state()['frame'], 0)
        hub.put(frame(), 3.5, 3000.0)
        state = hub.state()
        self.assertEqual((state['frame'], state['timeS'], state['wall']), (1, 3.5, 3000.0))


if __name__ == '__main__':
    unittest.main()
