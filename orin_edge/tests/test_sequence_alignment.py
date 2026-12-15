"""把识别到的完成片段对齐到标准顺序（纯函数，条目为合成数据）。

条目只含检查项名、时间与持续长度，不涉及真实录像或检测结果。
边界：只验证对齐结果（保留哪些条目、顺序如何），不判断识别对错。
"""
import unittest

from edge.core.recognition.alignment import MATCH_COST_S, align, item_score


class AlignTests(unittest.TestCase):
    """标准顺序对齐：哪些完成片段被保留、按什么顺序。"""

    def test_keeps_the_completions_that_follow_the_sequence(self):
        """验证只保留符合标准顺序的片段：b 之后又出现的一次 a 落选。"""
        items = [('a', 1, 2), ('b', 3, 2), ('a', 4, 2), ('c', 6, 2)]
        self.assertEqual(align(items, ['a', 'b', 'c']), [0, 1, 3], 'a second a after b does not fit a → b → c')

    def test_brief_flickers_never_pay_for_themselves(self):
        """验证极短闪烁条目的得分不足 1；单独出现时宁可丢弃，也不为凑数保留。"""
        self.assertLess(item_score(MATCH_COST_S), 1e-9)
        self.assertEqual(align([('a', 1, 0.2), ('a', 2, 3)], ['a']), [1])
        self.assertEqual(align([('a', 1, 0.2)], ['a']), [], 'a flicker alone is dropped, not kept for want of better')

    def test_the_longer_evidence_wins_a_slot(self):
        """验证同一个检查项只有一个槽位时，持续时间更长的那条被选中。"""
        self.assertEqual(align([('a', 1, 1), ('a', 2, 4)], ['a']), [1])

    def test_missing_steps_are_skipped_without_cost(self):
        """验证标准顺序里缺掉的步骤直接跳过，不影响其余条目对齐。"""
        self.assertEqual(align([('a', 1, 2), ('c', 5, 2)], ['a', 'b', 'c']), [0, 1])

    def test_repeats_in_the_sequence_take_one_completion_each(self):
        """验证标准顺序里重复出现的检查项各占一个槽位，按时间依次分配。"""
        items = [('dip', 1, 3), ('mark', 2, 3), ('dip', 3, 3), ('mark', 4, 3), ('dip', 5, 3)]
        self.assertEqual(align(items, ['dip', 'mark', 'dip', 'mark']), [0, 1, 2, 3])

    def test_order_follows_completion_time_not_input_order(self):
        """验证对齐结果返回按完成时间排的下标，与输入顺序无关。"""
        self.assertEqual(align([('b', 5, 2), ('a', 1, 2)], ['a', 'b']), [1, 0])

    def test_empty_inputs(self):
        """验证条目为空或标准顺序为空时都返回空列表。"""
        self.assertEqual(align([], ['a']), [])
        self.assertEqual(align([('a', 1, 2)], []), [])


if __name__ == '__main__':
    unittest.main()
