"""Layout helpers of the review video renderer (no video decoding)."""
import json
import unittest

import numpy as np

from project_config import ROOT
from render_sop_video import active, lane_spans, recognized_step, relevant, sample_at, step6_facts
from sop_analysis import Event

BINDING = json.loads((ROOT / 'prototype_sop/bindings/oil-tank-station40.json').read_text(encoding='utf-8'))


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

    def test_banner_shows_recognized_step_and_dip_number(self):
        events = [Event('v', 1, 2, 14, status='candidate', completed_units=1, completed=True),
                  Event('v', 3, 4, 14, status='candidate', completed_units=2, completed=True),
                  Event('v', 5, 6, 11, status='candidate', target_id='coupling_B')]
        self.assertEqual(recognized_step(events, 3.5), '6 蘸漆（第2次）')
        self.assertEqual(recognized_step(events, 5.5), '6 接头作紧固标识 · 接头B')
        self.assertIsNone(recognized_step(events, 2.5))

    def test_only_step_objects_are_drawn(self):
        self.assertTrue(relevant({'class_name': 'paint_pen'}, BINDING))
        self.assertFalse(relevant({'class_name': 'air_gun'}, BINDING))

    def test_step6_facts_use_binding_identity(self):
        box = lambda name, b: {'class_name': name, 'confidence': .9, 'bbox_xyxy': b}
        scene = [box('level_indicator', [10, 300, 40, 330]), box('coupling_with_plug_and_nut', [30, 250, 60, 280]),
                 box('coupling_with_plug_and_nut', [400, 250, 430, 280]), box('red_paint_can', [100, 100, 200, 200])]
        in_mouth, touch, _ = step6_facts(scene + [box('paint_pen', [395, 240, 410, 260])], BINDING)
        self.assertEqual((in_mouth, touch), (False, (True, 'coupling_B')))
        self.assertEqual(step6_facts(scene[3:], BINDING)[:2], (None, (None, None)))


if __name__ == '__main__':
    unittest.main()
