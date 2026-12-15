"""Frame time selection for wrench-head annotation."""
import unittest

from app.dataset.prepare_wrench_head_annotation import sample_times


class SampleTimesTests(unittest.TestCase):
    def test_interval_ranges_skip_existing(self):
        times, reasons = sample_times([(10, 12, 'a'), (11.6, 13, 'b')], 0.8, {10.8: 'x'})
        self.assertEqual(times, [10.0, 11.6, 12.4])
        self.assertEqual(reasons[11.6], 'a')


if __name__ == '__main__':
    unittest.main()
