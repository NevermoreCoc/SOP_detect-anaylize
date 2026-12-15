"""Workflow regressions: these fixtures are synthetic, not video accuracy tests."""
import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from app.video.cycle_segmentation import requirement_end_times, cycle_triggers
from app.analysis.sop_analysis import Event, analyze_cycle, load_config, read_events, validate_config, write_events

ROOT = Path(__file__).resolve().parents[1]


class OilTankSOPTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / 'config/sop.json')
        # One location can be assembled, tightened and marked before the next.
        sequence = [(1, None), (2, 'coupling_A'), (4, 'coupling_A'),
                    (6, 'coupling_A'), (14, None), (11, 'coupling_A'), (5, 'indicator'), (7, 'indicator'),
                    (12, 'indicator'), (2, 'coupling_B'), (4, 'coupling_B'),
                    (6, 'coupling_B'), (11, 'coupling_B'), (13, None), (8, None), (9, None), (10, None)]
        self.events = self.sequence(sequence)

    def sequence(self, sequence):
        return [Event('synthetic_oil_tank', i, i + 1, label, status='manual', target_id=target,
                      completed_units=2 if label == 1 else (1 if label == 14 else None), completed=True)
                for i, (label, target) in enumerate(sequence)]

    def analyze(self, events=None):
        events = self.events if events is None else events
        return analyze_cycle(events, self.config, 'synthetic_oil_tank', 0, len(self.events))

    def test_each_location_can_be_tightened_without_waiting_for_other_location(self):
        result = self.analyze()
        self.assertEqual(result['status'], 'PASS')
        self.assertTrue(result['all_required_completed'])
        self.assertEqual(result['completion_time_s'], len(self.events))

    def test_oring_and_marks_can_finish_in_either_order(self):
        pairs = [(e.label, e.target_id) for e in self.events]
        pairs = pairs[-4:] + pairs[:-4]
        self.assertEqual(self.analyze(self.sequence(pairs))['status'], 'PASS')

    def test_allowed_rework_does_not_trigger_rank_or_repeat_error(self):
        end = len(self.events)
        events = self.events + [replace(self.events[1], start_s=end, end_s=end + 1)]
        result = analyze_cycle(events, self.config, 'synthetic_oil_tank', 0, end + 1)
        self.assertEqual(result['status'], 'PASS')

    def test_wrong_target_predecessor_is_not_accepted(self):
        events = list(self.events)
        events[2] = replace(events[2], target_id='coupling_B')
        result = self.analyze(events)
        # The early nut at B is superseded by the later valid nut at B (rework);
        # it never fills coupling_A, so the cycle still fails.
        self.assertEqual(result['status'], 'FAIL')
        nut = next(r for r in result['requirements'] if r['label'] == 4)
        self.assertEqual(nut['observed_targets'], ['coupling_B'])
        self.assertEqual([(r['label'], r['target_id']) for r in result['rework']], [(4, 'coupling_B')])

    def test_wrong_target_predecessor_without_redo_is_order_error(self):
        events = [e for e in self.events if not (e.label == 4 and e.target_id == 'coupling_B')]
        events[2] = replace(events[2], target_id='coupling_B')
        self.assertIn('wrong_order', [i['type'] for i in self.analyze(events)['issues']])

    def test_mark_before_tightening_then_redone_is_rework_not_fail(self):
        early = replace(next(e for e in self.events if e.label == 11), start_s=1.5, end_s=1.8)
        events = sorted(self.events + [early], key=lambda e: e.start_s)
        result = self.analyze(events)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['rework'][0]['target_id'], 'coupling_A')
        self.assertNotIn('wrong_order', [i['type'] for i in result['issues']])

    def test_repeated_mark_same_location_cannot_fill_other_location(self):
        events = [replace(e, target_id='coupling_A') if e.label == 11 else e for e in self.events]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertFalse(result['all_required_completed'])

    def test_paint_dip_is_required_before_marking(self):
        events = [replace(e, label=0, completed=None, completed_units=None) if e.label == 14 else e
                  for e in self.events]
        result = self.analyze(events)
        self.assertFalse(result['all_required_completed'])
        self.assertIn(14, result['missing_steps'])
        self.assertIn('wrong_order', [issue['type'] for issue in result['issues']])

    def test_paint_dip_after_first_mark_is_too_late(self):
        events = list(self.events)
        dip_index = next(i for i, event in enumerate(events) if event.label == 14)
        dip, mark = events[dip_index:dip_index + 2]
        events[dip_index] = replace(mark, start_s=dip.start_s, end_s=dip.end_s)
        events[dip_index + 1] = replace(dip, start_s=mark.start_s, end_s=mark.end_s)
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn('wrong_order', [issue['type'] for issue in result['issues']])

    def test_paint_dip_count_requires_explicit_evidence(self):
        events = [replace(e, completed_units=None) if e.label == 14 else e for e in self.events]
        result = self.analyze(events)
        self.assertFalse(result['all_required_completed'])
        self.assertIn(14, [step['label'] for step in result['requirements'] if not step['completed']])

    def test_two_one_circle_clips_are_not_automatically_added(self):
        events = [replace(self.events[0], completed_units=1)] + self.events[1:]
        end = len(self.events)
        events.append(replace(events[0], start_s=end, end_s=end + 1))
        result = analyze_cycle(events, self.config, 'synthetic_oil_tank', 0, end + 1)
        self.assertEqual(result['status'], 'FAIL')

    def test_circle_count_must_be_explicit(self):
        events = [replace(e, completed_units=None) for e in self.events]
        self.assertEqual(self.analyze(events)['status'], 'INDETERMINATE')

    def test_label_without_completion_cannot_certify_full_cycle(self):
        events = [replace(e, completed=None, completed_units=None) for e in self.events]
        self.assertEqual(self.analyze(events)['status'], 'INDETERMINATE')

    def test_missing_target_identity_requires_review(self):
        events = [replace(e, target_id=None) for e in self.events]
        self.assertEqual(self.analyze(events)['status'], 'INDETERMINATE')

    def test_both_cleaning_operations_are_required_before_oring_installation(self):
        events = list(self.events)
        end = len(self.events)
        events[-3], events[-1] = (replace(events[-1], start_s=end - 3, end_s=end - 2),
                                   replace(events[-3], start_s=end - 1, end_s=end))
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn('wrong_order', [i['type'] for i in result['issues']])

    def test_all_completion_trigger_waits_for_oring_after_last_mark(self):
        end = len(self.events)
        self.assertEqual(requirement_end_times(self.events, self.config, [0], end), [end])

    def test_all_completion_trigger_waits_for_last_mark_when_oring_is_earlier(self):
        pairs = [(e.label, e.target_id) for e in self.events]
        events = self.sequence(pairs[-4:] + pairs[:-4])
        end = len(self.events)
        self.assertEqual(requirement_end_times(events, self.config, [0], end), [end])

    def test_completion_cannot_use_evidence_from_previous_cycle(self):
        self.assertEqual(requirement_end_times(self.events, self.config, [0, 9], len(self.events)), [])

    def test_clipped_completion_is_not_counted(self):
        result = analyze_cycle(self.events, self.config, 'synthetic_oil_tank', .5, len(self.events))
        self.assertFalse(result['all_required_completed'])
        self.assertEqual(result['status'], 'INDETERMINATE')

    def test_unknown_gap_does_not_hide_boundary_but_cycle_needs_review(self):
        events = [replace(e, start_s=e.start_s + .1) for e in self.events]
        end = len(self.events)
        self.assertEqual(requirement_end_times(events, self.config, [0], end), [end])
        self.assertEqual(analyze_cycle(events, self.config, 'synthetic_oil_tank', 0, end)['status'], 'INDETERMINATE')

    def test_tolerated_gap_needs_explicit_configured_limit(self):
        events = [replace(e, start_s=e.start_s + .1) for e in self.events]
        config = copy.deepcopy(self.config)
        config['max_tolerated_gap_s'] = .2
        result = analyze_cycle(events, config, 'synthetic_oil_tank', 0, len(self.events))
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(len(result['tolerated_gaps']), len(self.events))
        config['max_tolerated_gap_s'] = .05
        self.assertEqual(analyze_cycle(events, config, 'synthetic_oil_tank', 0, len(self.events))['status'],
                         'INDETERMINATE')

    def test_order_violation_cycle_still_closes_and_fails(self):
        events = list(self.events)
        end = len(self.events)
        events[-3], events[-1] = (replace(events[-1], start_s=end - 3, end_s=end - 2),
                                  replace(events[-3], start_s=end - 1, end_s=end))
        self.assertEqual(requirement_end_times(events, self.config, [0], end + 5), [end])
        self.assertEqual(analyze_cycle(events, self.config, 'synthetic_oil_tank', 0, end)['status'], 'FAIL')

    def test_completion_fields_survive_csv_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'events.csv'
            write_events(path, self.events)
            self.assertEqual(read_events(path), self.events)

    def test_dependency_cycles_are_rejected(self):
        config = copy.deepcopy(self.config)
        config['steps'][1]['prerequisites'] = [{'label': 4}]
        with self.assertRaisesRegex(ValueError, '循环'):
            validate_config(config)

    def test_same_target_prerequisite_must_cover_all_targets(self):
        config = copy.deepcopy(self.config)
        config['steps'][1]['required_targets'] = ['coupling_A']
        with self.assertRaisesRegex(ValueError, '覆盖'):
            validate_config(config)

    def test_all_completion_cannot_be_start_trigger(self):
        config = copy.deepcopy(self.config)
        config['cycle']['mode'] = 'auto'
        config['cycle']['start_trigger'] = {'type': 'requirements_complete'}
        with self.assertRaisesRegex(ValueError, '结束'):
            cycle_triggers(config)

    def test_all_completion_trigger_through_cycle_report_entrypoint(self):
        import json
        import app.video.cycle_report as cycle_report
        config = copy.deepcopy(self.config)
        config['cycle']['mode'] = 'auto'
        config['cycle']['start_trigger'] = {'type': 'step_start', 'label': 1}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_path = folder / 'sop.json'
            config_path.write_text(json.dumps(config), encoding='utf-8')
            event_path = folder / 'events.csv'
            write_events(event_path, self.events)
            summary = cycle_report.run(SimpleNamespace(config=config_path, events=event_path,
                video=None, auto=True, cycles=None, tracks=None, regions=None, output=folder / 'report'))
            self.assertEqual(summary['counts']['PASS'], 1)
            self.assertEqual(summary['cycles'][0]['cycle_end_s'], len(self.events))
            text = (folder / 'report/summary.md').read_text(encoding='utf-8')
            self.assertIn('全部必做项完成', text)

    def test_preassembled_plug_does_not_require_separate_plug_action(self):
        result = self.analyze()
        self.assertNotIn(3, result['expected_order'])
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(self.config['labels']['2'], '安装接头组件（接头＋堵头）')

    def test_bare_coupling_without_confirmed_plug_is_not_complete(self):
        events = [replace(e, completed=False) if e.label == 2 else e for e in self.events]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertFalse(result['all_required_completed'])

    def test_missing_alcohol_preparation_is_reported(self):
        events = [replace(e, label=0, completed=None) if e.label == 13 else e for e in self.events]
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn(13, result['missing_steps'])

    def test_alcohol_preparation_must_precede_pad_cleaning(self):
        events = list(self.events)
        first, second = events[-4], events[-3]
        events[-4] = replace(second, start_s=first.start_s, end_s=first.end_s)
        events[-3] = replace(first, start_s=second.start_s, end_s=second.end_s)
        result = self.analyze(events)
        self.assertEqual(result['status'], 'FAIL')
        self.assertTrue(any(i['type'] == 'wrong_order' and i.get('label') == 8 for i in result['issues']))


if __name__ == '__main__':
    unittest.main()
