"""看板推流：按预览宽度等比缩小后编码 JPEG。"""
import unittest

import cv2
import numpy as np

from video import push


def decode(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


class PushEncodeTest(unittest.TestCase):
    def test_shrinks_to_preview_width_keeping_ratio(self):
        got = decode(push.encode(np.zeros((480, 1280, 3), np.uint8), 320))
        self.assertEqual(got.shape[:2], (120, 320))

    def test_keeps_original_size_when_narrower_than_preview(self):
        got = decode(push.encode(np.zeros((120, 160, 3), np.uint8), 960))
        self.assertEqual(got.shape[:2], (120, 160))

    def test_send_reports_failure_without_raising(self):
        def poster(*args, **kwargs):
            raise OSError('看板不可达')

        self.assertFalse(push.send('http://board', 'station40', b'jpg', poster=poster))


if __name__ == '__main__':
    unittest.main()
