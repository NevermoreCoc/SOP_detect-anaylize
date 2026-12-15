"""Cycle splitting on synthetic events/tracks (logic checks, not recognition accuracy)."""
import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.video.cycle_segmentation import (analyze_cycles, cycle_triggers, read_manual_cycles, region_stays, segment_cycles,
                                step_runs, trigger_times, write_summary)
from app.video.hand_tracks import write_tracks
from app.video.region_rules import frames_to_events, recognize
from app.video.regions import load_regions
from app.analysis.sop_analysis import Event, load_config, read_events, write_events

ROOT = Path(__file__).resolve().parents[1]
FPS = 10
BIN, FIXTURE, OUTPUT, NOWHERE = (0.2, 0.8), (0.5, 0.5), (0.8, 0.8), (0.5, 0.1)


def frames(spec, fps=FPS):
    rows, idx = [], 0
    for left, right, count in spec:
        for _ in range(count):
            row = {'source_video': 'synthetic', 'frame_idx': idx, 'timestamp_s': idx / fps, 'fps': fps,
                   'valid': int(left is not None or right is not None)}
            for side, point in (('left', left), ('right', right)):
                row[f'{side}_present'] = int(point is not None)
                row[f'{side}_wrist_x'] = point[0] if point else None
                row[f'{side}_wrist_y'] = point[1] if point else None
            rows.append(row)
            idx += 1
    return rows


def one_cycle():
    return [(NOWHERE, NOWHERE, 5), (NOWHERE, BIN, 5), (NOWHERE, NOWHERE, 5), (FIXTURE, FIXTURE, 15),
            (NOWHERE, NOWHERE, 5), (NOWHERE, OUTPUT, 5), (NOWHERE, NOWHERE, 5)]


class SegmentTests(unittest.TestCase):
    def test_pairs_start_with_first_end(self):
        cycles, orphans = segment_cycles([1, 9, 15], [7, 13, 21], 25)
        self.assertEqual([(c['start_s'], c['end_s'], c['complete']) for c in cycles],
                         [(1, 7, True), (9, 13, True), (15, 21, True)])
        self.assertEqual(orphans, [])

    def test_missing_end_marks_cycle_incomplete(self):
        cycles, _ = segment_cycles([1, 9], [13], 20)
        self.assertEqual([(c['start_s'], c['end_s'], c['complete']) for c in cycles],
                         [(1, 9, False), (9, 13, True)])
        cycles, _ = segment_cycles([1, 9], [7], 20)
        self.assertEqual(cycles[-1], {'start_s': 9, 'end_s': 20, 'complete': False})

    def test_orphan_end_reported(self):
        _, orphans = segment_cycles([5], [3, 8, 9], 20)
        self.assertEqual(orphans, [3, 9])

    def test_no_end_trigger_means_next_start(self):
        cycles, orphans = segment_cycles([1, 5, 9], None, 12)
        self.assertEqual([(c['start_s'], c['end_s'], c['complete']) for c in cycles],
                         [(1, 5, True), (5, 9, True), (9, 12, False)])
        self.assertEqual(orphans, [])

    def test_step_runs_only_trusted_and_merged(self):
        events = [Event('v', 0, 1, 1, .9, 'predicted'), Event('v', 1, 2, 1, .8, 'predicted'),
                  Event('v', 3, 4, 1, .3, 'predicted'), Event('v', 5, 6, 1, None, 'rule')]
        self.assertEqual(step_runs(events, 1, .7), [(0, 2), (5, 6)])

    def test_region_stays(self):
        values = [False] * 3 + [True] * 3 + [None] * 2 + [True] * 3 + [False] * 3 + [True] + [False] * 2
        data = frames([(NOWHERE, NOWHERE, len(values))])
        # Lost hand inside the stay does not split it; a 0.1 s touch is filtered by min_dwell.
        self.assertEqual(region_stays(data, values, 0.3), [(0.3, 1.1, True, True)])
        self.assertEqual(len(region_stays(data, values, 0)), 2)
        # In the region from the first frame: no observed entry.
        self.assertEqual(region_stays(data, [True] * 4 + [False] * 2), [(0.0, 0.4, False, True)])
        # Hand lost at the end: no observed exit.
        self.assertEqual(region_stays(data, [False] * 2 + [True] * 2 + [None] * 2), [(0.2, 0.4, True, False)])

    def test_region_trigger_times(self):
        config = load_regions(ROOT / 'examples/demo_regions.json')
        data = frames(one_cycle() * 2)
        trigger = {'type': 'region_enter', 'hand': 'right', 'region': 'bin', 'min_dwell_s': 0.3}
        self.assertEqual(trigger_times(trigger, frames=data, region_config=config), [0.5, 5.0])
        trigger = {'type': 'region_exit', 'hand': 'right', 'region': 'output'}
        self.assertEqual(trigger_times(trigger, frames=data, region_config=config), [4.0, 8.5])
        with self.assertRaisesRegex(ValueError, '轨迹'):
            trigger_times(trigger, frames=None, region_config=config)

    def test_trigger_validation(self):
        sop = load_config(ROOT / 'examples/demo_sop.json')
        self.assertEqual(cycle_triggers(sop)[0], {'type': 'step_start', 'label': 1})
        for cycle in ({'mode': 'manual_time_range'},
                      {'mode': 'auto', 'start_trigger': {'type': 'step_start', 'label': 9}},
                      {'mode': 'auto', 'start_trigger': {'type': 'region_enter', 'hand': 'x', 'region': 'bin'}},
                      {'mode': 'auto', 'start_trigger': {'type': 'blink'}}):
            config = copy.deepcopy(sop)
            config['cycle'] = cycle
            with self.assertRaises(ValueError, msg=cycle):
                cycle_triggers(config)
        config = copy.deepcopy(sop)
        config['cycle'] = {'mode': 'auto', 'start_trigger': {'type': 'region_enter', 'hand': 'right', 'region': 'nope'}}
        with self.assertRaisesRegex(ValueError, '未定义'):
            cycle_triggers(config, {'bin'})


class MultiCycleReportTests(unittest.TestCase):
    def setUp(self):
        self.sop = load_config(ROOT / 'examples/demo_sop.json')
        self.events = read_events(ROOT / 'examples/demo_multicycle_events.csv')

    def test_demo_line_has_pass_fail_indeterminate_and_flags_unassigned_step(self):
        start, end = cycle_triggers(self.sop)
        starts = trigger_times(start, self.events)
        ends = trigger_times(end, self.events)
        cycles, orphans = segment_cycles(starts, ends, 25)
        summary = analyze_cycles(self.events, self.sop, 'synthetic_line', cycles, 'auto', [start, end], orphans)
        self.assertEqual([r['status'] for r in summary['cycles']], ['PASS', 'FAIL', 'INDETERMINATE'])
        self.assertEqual(summary['cycles'][1]['missing_steps'], [2])
        self.assertEqual(summary['counts'], {'PASS': 1, 'FAIL': 1, 'INDETERMINATE': 1})
        flagged = [span for span in summary['unassigned'] if span['steps_seen']]
        self.assertEqual(flagged, [{'start_s': 21, 'end_s': 25, 'steps_seen': [2]}])
        with tempfile.TemporaryDirectory() as directory:
            write_summary(summary, self.sop, directory)
            text = (Path(directory) / 'summary.md').read_text(encoding='utf-8')
            self.assertIn('共 3 轮：符合 1，异常 1，需复核 1', text)
            self.assertIn('可能漏切了一轮', text)
            self.assertTrue((Path(directory) / 'cycle_002/report.md').is_file())
            with (Path(directory) / 'cycles.csv').open(encoding='utf-8-sig') as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 3)

    def test_incomplete_cycle_never_passes(self):
        events = [event for event in self.events if event.start_s < 7]  # first cycle only
        cycles = [{'start_s': 1, 'end_s': 7, 'complete': False}]
        summary = analyze_cycles(events, self.sop, 'synthetic_line', cycles, 'auto', [None, None])
        self.assertEqual(summary['cycles'][0]['status'], 'INDETERMINATE')

    def test_manual_cycles_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cycles.csv'
            path.write_text('cycle,start_s,end_s\nA,1,7\nB,0:09,0:13\n', encoding='utf-8')
            cycles = read_manual_cycles(path)
            self.assertEqual([(c['name'], c['start_s'], c['end_s']) for c in cycles], [('A', 1, 7), ('B', 9, 13)])
            summary = analyze_cycles(self.events, self.sop, 'synthetic_line', cycles, 'manual')
            self.assertEqual([r['status'] for r in summary['cycles']], ['PASS', 'FAIL'])
            path.write_text('cycle,start_s,end_s\nA,1,7\nB,6,13\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '重叠'):
                read_manual_cycles(path)


class CycleScriptTests(unittest.TestCase):
    def args(self, **kwargs):
        defaults = dict(events=ROOT / 'examples/demo_multicycle_events.csv', auto=False, cycles=None, tracks=None,
                        regions=ROOT / 'examples/demo_regions.json', config=ROOT / 'examples/demo_sop.json',
                        video=None, output=None)
        defaults.update(kwargs)
        return SimpleNamespace(**defaults)

    def test_auto_mode_from_step_triggers(self):
        import app.video.cycle_report as cycle_report
        with tempfile.TemporaryDirectory() as directory:
            summary = cycle_report.run(self.args(auto=True, output=Path(directory) / 'out'))
            self.assertEqual(summary['cycle_count'], 3)
            with self.assertRaisesRegex(ValueError, '已有汇总'):
                cycle_report.run(self.args(auto=True, output=Path(directory) / 'out'))

    def test_must_choose_one_mode(self):
        import app.video.cycle_report as cycle_report
        with self.assertRaisesRegex(ValueError, '二选一'):
            cycle_report.run(self.args())

    def test_region_triggers_on_rule_recognizer_output(self):
        """Tracks -> rule events -> auto cycles from 'right hand enters bin'."""
        import app.video.cycle_report as cycle_report
        regions = load_regions(ROOT / 'examples/demo_regions.json')
        data = frames(one_cycle() * 3)
        events = frames_to_events(data, recognize(data, regions, 0, len(data)))
        sop = load_config(ROOT / 'examples/demo_sop.json')
        sop['cycle'] = {'mode': 'auto', 'end_trigger': None,
                        'start_trigger': {'type': 'region_enter', 'hand': 'right', 'region': 'bin', 'min_dwell_s': 0.3}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_events(path / 'events.csv', events)
            (path / 'sop.json').write_text(json.dumps(sop, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '--tracks'):
                cycle_report.run(self.args(events=path / 'events.csv', config=path / 'sop.json', auto=True,
                                           output=path / 'a'))
            write_tracks(path / 'hand_tracks.csv', data)
            summary = cycle_report.run(self.args(events=path / 'events.csv', config=path / 'sop.json', auto=True,
                                                 tracks=path / 'hand_tracks.csv', output=path / 'b'))
            # Three entries; the last cycle has no next start, so its end is unconfirmed.
            self.assertEqual([r['status'] for r in summary['cycles']], ['PASS', 'PASS', 'INDETERMINATE'])
            self.assertEqual(summary['cycles'][0]['evidence'], '区域规则（手腕位置）')


if __name__ == '__main__':
    unittest.main()
