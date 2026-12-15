import copy
import json
import tempfile
import unittest
from pathlib import Path

from app.video.prediction_events import to_events
from app.analysis.sop_analysis import Event, analyze_cycle, load_config, read_events, write_events, write_report

ROOT = Path(__file__).resolve().parents[1]


class SOPTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / 'examples/demo_sop.json')
        self.events = read_events(ROOT / 'examples/demo_events.csv')

    def analyze(self, events=None, config=None):
        return analyze_cycle(events if events is not None else self.events,
                             config or self.config, 'synthetic_demo', 0, 8)

    def test_complete_cycle_passes(self):
        result = self.analyze()
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['observed_order'], [1, 2, 3])
        self.assertEqual([item['duration_s'] for item in result['timeline']], [1, 2, 1])

    def test_missing_step_with_complete_evidence_fails(self):
        events = [Event(e.source_video, e.start_s, e.end_s, 0 if e.label == 2 else e.label) for e in self.events]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['missing_steps'], [2])

    def test_wrong_order_does_not_falsely_report_missing(self):
        events = [Event(e.source_video, e.start_s, e.end_s, {1: 2, 2: 1}.get(e.label, e.label)) for e in self.events]
        result = self.analyze(events)
        self.assertEqual(result['missing_steps'], [])
        self.assertIn('wrong_order', [issue['type'] for issue in result['issues']])

    def test_repeat_separated_by_idle_is_detected(self):
        events = self.events[:2] + [Event('synthetic_demo', 2, 2.5, 0), Event('synthetic_demo', 2.5, 3, 1)] + self.events[3:]
        result = self.analyze(events)
        self.assertIn('repeated_step', [issue['type'] for issue in result['issues']])

    def test_touching_same_action_chunks_are_one_occurrence(self):
        events = self.events[:1] + [Event('synthetic_demo', 1, 1.5, 1), Event('synthetic_demo', 1.5, 2, 1)] + self.events[2:]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['observed_order'], [1, 2, 3])

    def test_no_hand_is_not_idle_or_pass(self):
        events = self.events[:3] + [Event('synthetic_demo', 3, 5, None, None, 'no_hand')] + self.events[4:]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertEqual(result['evidence'], '视频模型推理')
        self.assertEqual(result['uncertain_intervals'][0]['reason'], 'no_hand')

    def test_unobserved_gap_prevents_pass(self):
        result = self.analyze(self.events[1:])
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertEqual(result['uncertain_intervals'][0]['start_s'], 0)

    def test_low_confidence_cannot_certify_step(self):
        events = [Event(e.source_video, e.start_s, e.end_s, e.label, .2 if e.label == 2 else .9, 'predicted') for e in self.events]
        self.assertEqual(self.analyze(events)['status'], 'INDETERMINATE')

    def test_timeout(self):
        self.config['steps'][1]['max_duration_s'] = 1
        self.assertIn('timeout', [issue['type'] for issue in self.analyze()['issues']])

    def test_overlapping_same_action_is_one_occurrence(self):
        result = self.analyze(self.events + [Event('synthetic_demo', 1.2, 1.8, 1, None, 'rule')])
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['observed_order'], [1, 2, 3])
        self.assertEqual(result['timeline'][0]['providers'], ['manual', 'rule'])

    def test_overlapping_different_actions_are_both_kept(self):
        result = self.analyze(self.events + [Event('synthetic_demo', 3.5, 4, 1)])
        self.assertEqual(result['observed_order'], [1, 2, 1, 3])
        self.assertIn('wrong_order', [issue['type'] for issue in result['issues']])

    def test_unconfirmed_business_rules_rejected(self):
        config = copy.deepcopy(self.config)
        config['confirmed'] = False
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pending.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '尚未确认'):
                load_config(path)

    def test_unknown_label_requires_review(self):
        events = [Event(e.source_video, e.start_s, e.end_s, 99 if e.label == 2 else e.label) for e in self.events]
        self.assertEqual(self.analyze(events)['status'], 'INDETERMINATE')

    def test_nan_times_rejected(self):
        with self.assertRaises(ValueError):
            self.analyze([Event('synthetic_demo', float('nan'), 1, 0)])

    def test_pending_duration_rules_do_not_invent_thresholds(self):
        config = copy.deepcopy(self.config)
        config['steps'][1]['min_duration_s'] = None
        config['steps'][1]['max_duration_s'] = None
        self.assertEqual(self.analyze(config=config)['status'], 'PASS')

    def test_csv_and_report_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_events(path / 'events.csv', self.events)
            self.assertEqual(read_events(path / 'events.csv'), self.events)
            write_report(self.analyze(), path / 'report')
            self.assertIn('符合已定义规则', (path / 'report/report.md').read_text(encoding='utf-8'))
            self.assertTrue((path / 'report/timeline.csv').is_file())

    def test_prediction_segmentation_keeps_unknown_boundary(self):
        predictions = [
            {'timestamp_s': 0, 'label': 1, 'confidence': .9, 'status': 'predicted'},
            {'timestamp_s': 1, 'label': None, 'confidence': None, 'status': 'no_hand'},
            {'timestamp_s': 2, 'label': 1, 'confidence': .8, 'status': 'predicted'},
        ]
        events = to_events(predictions, 'video', 3)
        self.assertEqual([e.status for e in events], ['predicted', 'no_hand', 'predicted'])
        self.assertEqual(events[-1].end_s, 3)


if __name__ == '__main__':
    unittest.main()
