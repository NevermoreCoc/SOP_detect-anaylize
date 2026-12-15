"""手部几何事实（edge.core.facts.hands），输入是合成关键点，不调用 MediaPipe。

关键点由测试自己按固定坐标编出来（张开的手、握拳、圆环），只验证几何计算与形态判断。
边界：不评价 MediaPipe 在真实画面上的准确率，也不做左右手标签判断。
"""
import math
import unittest

from edge.core.facts.hands import box_distance, finger_curl, frame_hands, grip_point, hand_facts, hand_pose_problem, holding_hand, pen_ends



def hand_at(x, y):
    """合成 21 个关键点：拇指尖与食指尖分别落在 (x, y) 两侧，其余堆在下方。"""
    points = [(x, y + 40)] * 21
    points[4], points[8] = (x - 5, y), (x + 5, y)
    return points


class HandFactTests(unittest.TestCase):
    """握点、框距、持笔手、笔两端与手部记录缩放。"""

    def test_grip_is_thumb_index_midpoint(self):
        """验证握点取拇指尖与食指尖的中点。"""
        self.assertEqual(grip_point(hand_at(100, 50)), (100, 50))

    def test_box_distance(self):
        """验证点到框的距离：框内为 0，框外按到框边的距离算。"""
        self.assertEqual(box_distance((5, 5), [0, 0, 10, 10]), 0)
        self.assertEqual(box_distance((13, 14), [0, 0, 10, 10]), 5)

    def test_holding_hand_is_nearest_regardless_of_label(self):
        """验证持笔手只按握点与笔框的距离取最近那只；只剩一只离得远、或两只重叠时返回 None。"""
        pen = [100, 100, 140, 200]
        hands = [hand_at(400, 400), hand_at(120, 110)]
        self.assertEqual(holding_hand(pen, hands, .25), 1)
        self.assertIsNone(holding_hand(pen, [hand_at(400, 400)], .25))
        self.assertIsNone(holding_hand(pen, [hand_at(120, 110), hand_at(120, 110)], .25))

    def test_pen_tail_is_corner_near_grip(self):
        """验证笔尾取靠近握点的那个框角，另一端即为笔尖。"""
        tail, tip = pen_ends([100, 100, 140, 200], (138, 105))
        self.assertEqual((tail, tip), ((140, 100), (100, 200)))

    def test_frame_hands_scales_normalized_points(self):
        """验证归一化关键点按画面宽高换算成像素坐标。"""
        record = {'hands': [{'landmarks': [[.5, .25]] * 21}]}
        self.assertEqual(frame_hands(record, 544, 960)[0][0], (272.0, 240.0))



def open_hand(x=100, y=300, scale=1.0):
    """合成一只朝上的张开手：腕点在下方，四指在掌上方伸直（像素坐标）。"""
    pts = [(0, 0)] + [(-20 - 10 * k, -15 - 10 * k) for k in range(4)]   # 腕点与拇指 1-4（向外张开）
    for dx in (-15, -5, 5, 15):                                          # 食指到小指：MCP、PIP、DIP、TIP
        pts += [(dx, -60), (dx, -90), (dx, -110), (dx, -130)]
    return [(x + px * scale, y + py * scale) for px, py in pts]


def fist(x=100, y=300):
    """合成一只握拳：把各指尖折回掌心附近。"""
    pts = open_hand(x, y)
    for tip, pip in ((8, 6), (12, 10), (16, 14), (20, 18)):
        pts[tip] = (pts[tip][0], y - 50)
    pts[4] = (x - 5, y - 45)
    return pts


class HandShapeTests(unittest.TestCase):
    """手形判断：手指卷曲度与关键点形态是否像一只手。"""

    def test_finger_curl_is_low_for_an_open_hand_and_high_for_a_fist(self):
        """验证张开手卷曲度低、握拳高，且卷曲度与手的尺度无关。"""
        self.assertLess(finger_curl(open_hand()), 0.05)
        self.assertGreater(finger_curl(fist()), 0.4)
        self.assertAlmostEqual(finger_curl(open_hand(scale=2)), finger_curl(open_hand()), 'scale free')

    def test_pose_check_rejects_crowded_or_face_like_points(self):
        """验证张开手判为手，点挤在一起时提示"挤在一起"，圆环状点（腕在中间）提示像人脸。"""
        self.assertIsNone(hand_pose_problem(open_hand()), 'wrist at the edge of the spread: a hand')
        self.assertIn('挤在一起', hand_pose_problem(open_hand(scale=0.1)))
        ring = [(100 + 60 * math.cos(a / 21 * 6.283), 100 + 60 * math.sin(a / 21 * 6.283)) for a in range(21)]
        ring[0] = (100, 100)    # 把"腕点"放在圆团中心
        self.assertIn('人脸', hand_pose_problem(ring))
        facts = hand_facts(fist())
        self.assertEqual(set(facts), {'grip', 'wrist', 'curl', 'poseProblem'})


if __name__ == '__main__':
    unittest.main()
