"""Hand geometry facts on synthetic landmarks (no MediaPipe)."""
import unittest
from pathlib import Path

from hand_facts import box_distance, frame_hands, grip_point, holding_hand, pen_ends
from step6_atoms import hand_fact, load_rules

ROOT = Path(__file__).resolve().parents[1]


def hand_at(x, y):
    """21 landmarks with thumb tip and index tip around (x, y)."""
    points = [(x, y + 40)] * 21
    points[4], points[8] = (x - 5, y), (x + 5, y)
    return points


class HandFactTests(unittest.TestCase):
    def test_grip_is_thumb_index_midpoint(self):
        self.assertEqual(grip_point(hand_at(100, 50)), (100, 50))

    def test_box_distance(self):
        self.assertEqual(box_distance((5, 5), [0, 0, 10, 10]), 0)
        self.assertEqual(box_distance((13, 14), [0, 0, 10, 10]), 5)

    def test_holding_hand_is_nearest_regardless_of_label(self):
        pen = [100, 100, 140, 200]
        hands = [hand_at(400, 400), hand_at(120, 110)]
        self.assertEqual(holding_hand(pen, hands, .25), 1)
        self.assertIsNone(holding_hand(pen, [hand_at(400, 400)], .25))
        self.assertIsNone(holding_hand(pen, [hand_at(120, 110), hand_at(120, 110)], .25))

    def test_pen_tail_is_corner_near_grip(self):
        tail, tip = pen_ends([100, 100, 140, 200], (138, 105))
        self.assertEqual((tail, tip), ((140, 100), (100, 200)))

    def test_frame_hands_scales_normalized_points(self):
        record = {'hands': [{'landmarks': [[.5, .25]] * 21}]}
        self.assertEqual(frame_hands(record, 544, 960)[0][0], (272.0, 240.0))

    def test_step6_hand_fact_reports_held_pen(self):
        rules = load_rules(ROOT / 'config/step6_atom_rules.v1.json')
        preds = [{'class_name': 'paint_pen', 'confidence': .9, 'bbox_xyxy': [100, 100, 140, 200]}]
        record = {'hands': [{'landmarks': [[x / 544, y / 960] for x, y in hand_at(120, 110)]}]}
        fact = hand_fact(preds, record, rules, (544, 960))
        self.assertTrue(fact['pen_held'])
        self.assertEqual(hand_fact(preds, None, rules, (544, 960)), {'hands': None})
        self.assertIsNone(hand_fact([], record, rules, (544, 960))['pen_held'])


if __name__ == '__main__':
    unittest.main()
