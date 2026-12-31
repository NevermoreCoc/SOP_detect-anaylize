"""油箱摞跟踪的单元测试：编号稳定、遮挡、拆框、搬走与批次起止。全部用合成框。"""
import unittest

from edge.recognition.stacks import StackTracker

TOP, MIDDLE, BOTTOM = [360, 50, 720, 440], [450, 450, 670, 760], [450, 770, 620, 900]


def shift(box, dx=0, dy=0):
    """平移一个框。"""
    return [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy]


class StackTrackerTests(unittest.TestCase):
    """每 0.5 秒送一帧，核对编号与事件。"""

    def setUp(self):
        self.tracker, self.t, self.events = StackTracker(), 0.0, []

    def feed(self, seconds, *boxes, confidence=0.9):
        """连续 seconds 秒看到同样的框，累积事件。"""
        for _ in range(int(seconds * 2)):
            self.events += self.tracker.update(self.t, [(b, confidence) for b in boxes])
            self.t += 0.5

    def boxes(self):
        """{编号: 框}。"""
        return {s['id']: s['box'] for s in self.tracker.current()}

    def kinds(self):
        """事件类型列表。"""
        return [e['type'] for e in self.events]

    def test_ids_are_numbered_top_to_bottom(self):
        self.feed(3, BOTTOM, TOP, MIDDLE)
        self.assertEqual(self.boxes(), {'B1-S1': TOP, 'B1-S2': MIDDLE, 'B1-S3': BOTTOM})
        self.assertEqual(self.events[0], {'type': 'batch_started', 't': 0.0, 'batch': 1})

    def test_flash_and_low_confidence_do_not_create_stacks(self):
        self.feed(0.5, TOP)
        self.feed(3)
        self.feed(3, MIDDLE, confidence=0.3)
        self.assertEqual(self.events, [])

    def test_occluded_stack_keeps_id_and_last_position(self):
        self.feed(3, TOP, MIDDLE, BOTTOM)
        self.feed(30, TOP, BOTTOM)
        middle = self.tracker.current()[1]
        self.assertEqual((middle['id'], middle['visible'], middle['box']), ('B1-S2', False, MIDDLE))
        self.feed(2, TOP, MIDDLE, BOTTOM)
        self.assertTrue(self.tracker.current()[1]['visible'])
        self.assertNotIn('stack_removed', self.kinds())

    def test_layers_detected_separately_stay_one_stack(self):
        self.feed(3, TOP, MIDDLE)
        layers = [[450, 450 + 62 * i, 670, 512 + 62 * i] for i in range(5)]
        self.feed(2, TOP, *layers)
        self.assertEqual(self.boxes(), {'B1-S1': TOP, 'B1-S2': MIDDLE})

    def test_start_while_a_stack_is_split_into_layers(self):
        self.tracker = StackTracker(expected=3)
        layers = [[450, 450 + 30 * i, 670, 510 + 30 * i] for i in range(5)] + [[450, 602, 670, 760]]
        self.feed(3, TOP, BOTTOM, *layers)
        self.assertEqual(self.boxes(), {'B1-S1': TOP, 'B1-S2': MIDDLE, 'B1-S3': BOTTOM})
        self.feed(3, TOP, MIDDLE, BOTTOM)
        self.assertEqual(self.boxes(), {'B1-S1': TOP, 'B1-S2': MIDDLE, 'B1-S3': BOTTOM})

    def test_layers_already_numbered_are_merged_when_the_hidden_stack_shows(self):
        self.tracker = StackTracker(expected=3)
        layers = [450, 450, 670, 620], [450, 550, 670, 760]
        self.feed(3, TOP, *layers)
        self.feed(3, TOP, *layers, BOTTOM)
        self.assertEqual(self.boxes(), {'B1-S1': TOP, 'B1-S2': MIDDLE, 'B1-S4': BOTTOM})
        self.assertIn('stack_merged', self.kinds())

    def test_separate_stacks_are_never_merged(self):
        self.tracker = StackTracker(expected=2)
        self.feed(3, TOP, MIDDLE, BOTTOM)
        self.assertEqual(len(self.boxes()), 3)

    def test_stack_pushed_in_one_jump_keeps_id(self):
        self.feed(3, TOP, MIDDLE, BOTTOM)
        self.feed(3, TOP, MIDDLE, shift(BOTTOM, 120))
        self.assertEqual(self.boxes()['B1-S3'], shift(BOTTOM, 120))
        self.assertEqual(self.kinds().count('stack_added'), 3)

    def test_carried_stack_does_not_take_over_a_removed_one(self):
        self.feed(3, TOP, MIDDLE, BOTTOM)
        self.feed(5, TOP, MIDDLE)
        self.feed(0.5, TOP, shift(MIDDLE, 60, 260))   # 中摞从下摞原来的位置上方搬过去
        end_of_middle = self.t - 0.5
        self.feed(50, TOP)
        removed = {e['stack']: e['t'] for e in self.events if e['type'] == 'stack_removed'}
        self.assertEqual(removed, {'B1-S3': 2.5, 'B1-S2': end_of_middle})

    def test_occluded_stack_returning_in_place_is_not_taken_by_its_neighbour(self):
        self.feed(3, MIDDLE, BOTTOM)
        self.feed(5, MIDDLE)
        self.feed(0.5, BOTTOM)                        # 下摞露出来的同一刻，中摞恰好被挡住
        states = {s['id']: (s['box'], s['visible']) for s in self.tracker.current()}
        self.assertEqual(states, {'B1-S1': (MIDDLE, False), 'B1-S2': (BOTTOM, True)})

    def test_batch_ends_when_table_is_empty_and_next_batch_restarts_numbering(self):
        self.feed(3, TOP, MIDDLE)
        self.feed(9)
        self.assertNotIn('batch_ended', self.kinds())
        self.feed(3)
        self.assertEqual(self.events[-1], {'type': 'batch_ended', 't': 2.5, 'batch': 1, 'start': 0.0})
        self.feed(3, TOP)
        self.assertEqual(list(self.boxes()), ['B2-S1'])

    def test_stream_break_does_not_count_as_leaving(self):
        self.feed(3, TOP, MIDDLE)
        self.t += 900
        self.feed(5, shift(TOP, 10), MIDDLE)
        self.assertEqual(self.boxes(), {'B1-S1': shift(TOP, 10), 'B1-S2': MIDDLE})
        self.assertNotIn('stack_removed', self.kinds())

    def test_unknown_setting_is_rejected(self):
        with self.assertRaises(ValueError):
            StackTracker({'removeAfterS': 3})


if __name__ == '__main__':
    unittest.main()
