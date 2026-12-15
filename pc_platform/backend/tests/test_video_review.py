import unittest
from unittest.mock import patch

import numpy as np

from app.video.roi_preview import read_frame


class BrokenSeekCapture:
    """An indexed seek returns a different frame while sequential PTS are valid."""
    def __init__(self):
        self.index = -1

    def isOpened(self):
        return True

    def get(self, key):
        import cv2
        return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_COUNT: 100,
                cv2.CAP_PROP_POS_MSEC: self.index * 1000 / 30}.get(key, 0)

    def set(self, key, value):
        self.index = 80

    def grab(self):
        self.index += 1
        return self.index < 100

    def retrieve(self):
        return True, np.full((2, 2, 3), self.index, dtype=np.uint8)

    def read(self):
        self.grab()
        return self.retrieve()

    def release(self):
        pass


class VideoReviewTests(unittest.TestCase):
    def test_roi_preview_uses_sequential_timestamp_when_seek_index_is_broken(self):
        with patch('cv2.VideoCapture', return_value=BrokenSeekCapture()):
            image, frame_idx = read_frame('broken_seek.mp4', .5)
        self.assertEqual(int(image[0, 0, 0]), 15)
        self.assertEqual(frame_idx, 15)


if __name__ == '__main__':
    unittest.main()
