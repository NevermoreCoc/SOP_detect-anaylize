"""Layout helpers of the review video renderer (no video decoding)."""
import unittest

import numpy as np

from render_sop_video import active, lane_spans, sample_at
from sop_analysis import Event


class RenderHelperTests(unittest.TestCase):
    def test_lane_spans_clip_to_window_and_skip_other_labels(self):
        events = [Event('v', 305, 315, 14), Event('v', 320, 330, 11), Event('v', 330, 340, 0)]
        self.assertEqual(lane_spans(events, 310, 350, 400), [(0, 50, 14), (100, 200, 11)])

    def test_active_events_half_open(self):
        events = [Event('v', 1, 2, 14), Event('v', 2, 3, 12)]
        self.assertEqual([e.label for e in active(events, 2)], [12])

    def test_sample_held_at_most_hold_seconds(self):
        times = np.array([0.0, 0.1, 0.2])
        samples = ['a', 'b', 'c']
        self.assertEqual(sample_at(samples, times, 0.15, 0.15), 'b')
        self.assertIsNone(sample_at(samples, times, 0.5, 0.15))
        self.assertIsNone(sample_at(samples, times, -0.1, 0.15))


if __name__ == '__main__':
    unittest.main()
