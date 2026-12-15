"""Alignment of recognized completions to a standard sequence (pure, synthetic items)."""
import unittest

from app.recognition.sequence_alignment import MATCH_COST_S, align, item_score


class AlignTests(unittest.TestCase):
    def test_keeps_the_completions_that_follow_the_sequence(self):
        items = [('a', 1, 2), ('b', 3, 2), ('a', 4, 2), ('c', 6, 2)]
        self.assertEqual(align(items, ['a', 'b', 'c']), [0, 1, 3], 'a second a after b does not fit a → b → c')

    def test_brief_flickers_never_pay_for_themselves(self):
        self.assertLess(item_score(MATCH_COST_S), 1e-9)
        self.assertEqual(align([('a', 1, 0.2), ('a', 2, 3)], ['a']), [1])
        self.assertEqual(align([('a', 1, 0.2)], ['a']), [], 'a flicker alone is dropped, not kept for want of better')

    def test_the_longer_evidence_wins_a_slot(self):
        self.assertEqual(align([('a', 1, 1), ('a', 2, 4)], ['a']), [1])

    def test_missing_steps_are_skipped_without_cost(self):
        self.assertEqual(align([('a', 1, 2), ('c', 5, 2)], ['a', 'b', 'c']), [0, 1])

    def test_repeats_in_the_sequence_take_one_completion_each(self):
        items = [('dip', 1, 3), ('mark', 2, 3), ('dip', 3, 3), ('mark', 4, 3), ('dip', 5, 3)]
        self.assertEqual(align(items, ['dip', 'mark', 'dip', 'mark']), [0, 1, 2, 3])

    def test_order_follows_completion_time_not_input_order(self):
        self.assertEqual(align([('b', 5, 2), ('a', 1, 2)], ['a', 'b']), [1, 0])

    def test_empty_inputs(self):
        self.assertEqual(align([], ['a']), [])
        self.assertEqual(align([('a', 1, 2)], []), [])


if __name__ == '__main__':
    unittest.main()
