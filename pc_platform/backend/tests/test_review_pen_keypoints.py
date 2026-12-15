"""Keypoint review comparisons on synthetic labels and predictions."""
import tempfile
import unittest
from pathlib import Path

from app.dataset.review_pen_keypoints import compare, read_label, summarize


class ReviewTests(unittest.TestCase):
    def test_read_label_scales_and_handles_unlabeled_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.txt'
            path.write_text('1 0.5 0.5 0.1 0.1 0.5 0.25 2 0 0 0\n', encoding='utf-8')
            self.assertEqual(read_label(path, 100, 200), {'cls': 1, 'tip': (50.0, 50.0), 'tail': None})
            path.write_text('', encoding='utf-8')
            self.assertIsNone(read_label(path, 100, 200))

    def test_compare_and_summarize(self):
        label = {'cls': 1, 'tip': (50, 50), 'tail': (50, 0)}
        good = compare(label, {'cls': 1, 'tip': [53, 54, .9], 'tail': [50, 10, .9]})
        wrong = compare({'cls': 0, 'tip': (0, 0), 'tail': None}, {'cls': 1, 'tip': [0, 0, .9], 'tail': [9, 9, .9]})
        missed = compare(label, None)
        self.assertEqual((good['tip_error_px'], good['tail_error_px']), (5.0, 10.0))
        s = summarize([good, wrong, missed])
        self.assertEqual((s['missed'], s['hidden_labeled'], s['hidden_found'], s['visible_called_hidden']), (1, 1, 1, 1))
        self.assertEqual(s['tail_error_max_px'], 10.0)


if __name__ == '__main__':
    unittest.main()
