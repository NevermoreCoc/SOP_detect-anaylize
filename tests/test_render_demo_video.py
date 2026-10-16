"""Demo video state logic: banner text, current event and progress chips (no video)."""
import unittest

from render_demo_video import banner_text, chip_states, current, key_moment
from sop_analysis import Event

SPEC = {'banner': {'14': '工步6 · 蘸漆', '11': '工步6 · 接头作紧固标识'}, 'countLabel': 14, 'showTarget': {'11': True},
        'targetNames': {'coupling_B': '接头B'},
        'chips': [{'name': '蘸漆', 'labels': [14]}, {'name': '接头B', 'labels': [11], 'target': 'coupling_B'},
                  {'name': '指示器', 'labels': [12], 'manual': True}, {'name': '两圈', 'labels': [1], 'notRecognized': True}]}
EVENTS = [(Event('v', 1, 2, 14, status='candidate', completed_units=1, completed=True), 'auto'),
          (Event('v', 3, 4, 11, status='candidate', target_id='coupling_B'), 'candidate'),
          (Event('v', 3.5, 4.5, 11, status='candidate'), 'candidate')]


class DemoStateTests(unittest.TestCase):
    def test_banner(self):
        self.assertEqual(banner_text(SPEC, *EVENTS[0]), '工步6 · 蘸漆（第1次）')
        self.assertEqual(banner_text(SPEC, *EVENTS[1]), '工步6 · 接头作紧固标识 · 接头B')
        self.assertEqual(banner_text(SPEC, *EVENTS[2]), '工步6 · 接头作紧固标识 · 位置未知')

    def test_current_prefers_earliest_and_none_when_idle(self):
        self.assertEqual(current(EVENTS, 3.7)[0].target_id, 'coupling_B')
        self.assertIsNone(current(EVENTS, 2.5))

    def test_chip_progression(self):
        self.assertEqual(chip_states(SPEC, EVENTS, 0.5), ['idle', 'idle', 'manual', 'review'])
        self.assertEqual(chip_states(SPEC, EVENTS, 1.5), ['active', 'idle', 'manual', 'review'])
        self.assertEqual(chip_states(SPEC, EVENTS, 3.2), ['done', 'active', 'manual', 'review'])
        # A candidate never turns green, only "待确认".
        self.assertEqual(chip_states(SPEC, EVENTS, 5), ['done', 'candidate', 'manual', 'review'])

    def test_key_frame_from_longest_event(self):
        node = {'labels': [11]}
        self.assertEqual(key_moment(node, EVENTS), 3.5)
        self.assertIsNone(key_moment({'labels': [5]}, EVENTS))


if __name__ == '__main__':
    unittest.main()
