"""Hand geometry facts on synthetic landmarks (no MediaPipe)."""
import math
import unittest

from app.recognition.hand_facts import box_distance, finger_curl, frame_hands, grip_point, hand_facts, hand_pose_problem, holding_hand, pen_ends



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



def open_hand(x=100, y=300, scale=1.0):
    """A flat hand pointing up: wrist at the bottom, fingers straight above the palm (pixels)."""
    pts = [(0, 0)] + [(-20 - 10 * k, -15 - 10 * k) for k in range(4)]   # wrist, thumb 1-4 (spread outwards)
    for dx in (-15, -5, 5, 15):                                          # index..little: MCP, PIP, DIP, TIP
        pts += [(dx, -60), (dx, -90), (dx, -110), (dx, -130)]
    return [(x + px * scale, y + py * scale) for px, py in pts]


def fist(x=100, y=300):
    """Fingertips folded back onto the palm."""
    pts = open_hand(x, y)
    for tip, pip in ((8, 6), (12, 10), (16, 14), (20, 18)):
        pts[tip] = (pts[tip][0], y - 50)
    pts[4] = (x - 5, y - 45)
    return pts


class HandShapeTests(unittest.TestCase):
    def test_finger_curl_is_low_for_an_open_hand_and_high_for_a_fist(self):
        self.assertLess(finger_curl(open_hand()), 0.05)
        self.assertGreater(finger_curl(fist()), 0.4)
        self.assertAlmostEqual(finger_curl(open_hand(scale=2)), finger_curl(open_hand()), 'scale free')

    def test_pose_check_rejects_crowded_or_face_like_points(self):
        self.assertIsNone(hand_pose_problem(open_hand()), 'wrist at the edge of the spread: a hand')
        self.assertIn('挤在一起', hand_pose_problem(open_hand(scale=0.1)))
        ring = [(100 + 60 * math.cos(a / 21 * 6.283), 100 + 60 * math.sin(a / 21 * 6.283)) for a in range(21)]
        ring[0] = (100, 100)    # "wrist" in the middle of a round blob
        self.assertIn('人脸', hand_pose_problem(ring))
        facts = hand_facts(fist())
        self.assertEqual(set(facts), {'grip', 'wrist', 'curl', 'poseProblem'})


if __name__ == '__main__':
    unittest.main()
