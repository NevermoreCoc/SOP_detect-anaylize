"""Rule recognizer on synthetic wrist tracks (format and logic checks, not accuracy)."""
import copy
import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.video.hand_tracks import read_tracks, write_tracks
from app.video.region_rules import dwell_intervals, frames_to_events, hand_memberships, recognize, validate_rules
from app.video.regions import load_regions
from app.analysis.sop_analysis import analyze_cycle, load_config

ROOT = Path(__file__).resolve().parents[1]
FPS = 10
BIN, FIXTURE, OUTPUT, NOWHERE = (0.2, 0.8), (0.5, 0.5), (0.8, 0.8), (0.5, 0.1)


def frames(spec, fps=FPS, start=0, skip=()):
    """spec: list of (left, right, n_frames); each hand is a point or None."""
    rows, idx = [], start
    for left, right, count in spec:
        for _ in range(count):
            if idx not in skip:
                row = {'source_video': 'synthetic', 'frame_idx': idx, 'timestamp_s': idx / fps, 'fps': fps,
                       'valid': int(left is not None or right is not None)}
                for side, point in (('left', left), ('right', right)):
                    row[f'{side}_present'] = int(point is not None)
                    row[f'{side}_wrist_x'] = point[0] if point else None
                    row[f'{side}_wrist_y'] = point[1] if point else None
                rows.append(row)
            idx += 1
    return rows


def labels_of(states):
    return [label if status == 'rule' else status for label, status in states]


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.config = load_regions(ROOT / 'examples/demo_regions.json')
        self.sop = load_config(ROOT / 'examples/demo_sop.json')

    def run_rules(self, data, config=None, total=None):
        return recognize(data, config or self.config, 0, total)

    def test_long_enough_stay_is_step_short_stay_is_idle(self):
        data = frames([(NOWHERE, NOWHERE, 5), (NOWHERE, BIN, 4), (NOWHERE, NOWHERE, 5), (NOWHERE, BIN, 2),
                       (NOWHERE, NOWHERE, 5)])
        states = labels_of(self.run_rules(data))
        self.assertEqual(states[5:9], [1] * 4)      # 0.4 s >= 0.3 s
        self.assertEqual(states[14:16], [0, 0])     # 0.2 s pass-through, fully observed
        self.assertEqual(states[0], 0)

    def test_missing_hand_is_never_idle(self):
        data = frames([(None, None, 3), (NOWHERE, None, 3)])
        self.assertEqual(labels_of(self.run_rules(data)), ['no_hand'] * 3 + ['unknown'] * 3)

    def test_stay_cut_short_by_lost_hand_is_unknown(self):
        data = frames([(NOWHERE, NOWHERE, 3), (NOWHERE, BIN, 2), (NOWHERE, None, 3), (NOWHERE, NOWHERE, 3)])
        states = labels_of(self.run_rules(data))
        self.assertEqual(states[3:5], ['unknown', 'unknown'])

    def test_frame_gap_also_makes_short_stay_unknown(self):
        data = frames([(NOWHERE, NOWHERE, 3), (NOWHERE, BIN, 2), (NOWHERE, NOWHERE, 3)], skip={5})
        self.assertEqual(labels_of(self.run_rules(data))[3:5], ['unknown', 'unknown'])

    def test_both_hands_rule(self):
        data = frames([(FIXTURE, FIXTURE, 10), (FIXTURE, NOWHERE, 10), (FIXTURE, None, 2)])
        states = labels_of(self.run_rules(data))
        self.assertEqual(states[:10], [2] * 10)
        self.assertEqual(states[10], 0)
        self.assertEqual(states[20:], ['unknown', 'unknown'])   # cannot tell whether right hand is there

    def test_conflicting_rules_unknown_unless_rule_order(self):
        config = copy.deepcopy(self.config)
        config['rules'].append({'label': 3, 'hand': 'left', 'region': 'bin', 'min_dwell_s': 0.3})
        data = frames([(BIN, BIN, 5)])
        self.assertEqual(labels_of(self.run_rules(data, config)), ['unknown'] * 5)
        config['overlap_policy'] = 'rule_order'
        self.assertEqual(labels_of(self.run_rules(data, config)), [1] * 5)

    def test_dropout_bridging_is_opt_in(self):
        data = frames([(NOWHERE, BIN, 2), (NOWHERE, None, 1), (NOWHERE, BIN, 2), (NOWHERE, NOWHERE, 2)])
        self.assertEqual(labels_of(self.run_rules(data))[:5], ['unknown'] * 5)
        config = copy.deepcopy(self.config)
        config['max_dropout_s'] = 0.1
        self.assertEqual(labels_of(self.run_rules(data, config))[:5], [1] * 5)
        config['max_dropout_s'] = 0.05   # shorter than the 1-frame gap: not bridged
        self.assertEqual(labels_of(self.run_rules(data, config))[2], 'unknown')

    def test_rule_validation(self):
        bad = [
            {'label': 1, 'hand': 'right', 'region': 'nowhere', 'min_dwell_s': 0.3},
            {'label': 1, 'hand': 'third', 'region': 'bin', 'min_dwell_s': 0.3},
            {'label': 1, 'hand': 'right', 'region': 'bin', 'min_dwell_s': None},
            {'label': 0, 'hand': 'right', 'region': 'bin', 'min_dwell_s': 0.3},
        ]
        for rule in bad:
            config = copy.deepcopy(self.config)
            config['rules'] = [rule]
            with self.assertRaises(ValueError, msg=rule):
                validate_rules(config, idle_label=0)

    def test_events_keep_frame_gaps_uncovered(self):
        data = frames([(NOWHERE, NOWHERE, 10)], skip={4, 5})
        events = frames_to_events(data, self.run_rules(data))
        self.assertEqual([(e.start_s, e.end_s) for e in events], [(0, 0.4), (0.6, 1.0)])

    def test_dwell_table(self):
        data = frames([(NOWHERE, BIN, 4), (FIXTURE, FIXTURE, 3)])
        rows = dwell_intervals(data, hand_memberships(data, self.config))
        self.assertEqual([(r['hand'], r['region'], r['start_s'], r['duration_s']) for r in rows],
                         [('right', 'bin', 0.0, 0.4), ('left', 'fixture', 0.4, 0.3), ('right', 'fixture', 0.4, 0.3)])

    def synthetic_cycle(self):
        return frames([(NOWHERE, NOWHERE, 5), (NOWHERE, BIN, 5), (NOWHERE, NOWHERE, 5),
                       (FIXTURE, FIXTURE, 15), (NOWHERE, NOWHERE, 5), (NOWHERE, OUTPUT, 5), (NOWHERE, NOWHERE, 5)])

    def test_rule_events_feed_sop_analysis(self):
        data = self.synthetic_cycle()
        events = frames_to_events(data, self.run_rules(data, total=len(data)))
        result = analyze_cycle(events, self.sop, 'synthetic', 0, 4.5, evidence='区域规则（手腕位置）')
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['observed_order'], [1, 2, 3])
        self.assertEqual(result['evidence'], '区域规则（手腕位置）')

    def test_rule_events_detect_missing_step(self):
        data = frames([(NOWHERE, NOWHERE, 5), (FIXTURE, FIXTURE, 15), (NOWHERE, OUTPUT, 5), (NOWHERE, NOWHERE, 5)])
        events = frames_to_events(data, self.run_rules(data, total=len(data)))
        result = analyze_cycle(events, self.sop, 'synthetic', 0, 3)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['missing_steps'], [1])

    def test_script_from_tracks_file(self):
        import app.recognition.rule_recognizer as rule_recognizer
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_tracks(path / 'hand_tracks.csv', self.synthetic_cycle())
            self.assertEqual(read_tracks(path / 'hand_tracks.csv'), self.synthetic_cycle())
            args = SimpleNamespace(video=None, tracks=path / 'hand_tracks.csv', regions=ROOT / 'examples/demo_regions.json',
                                   config=ROOT / 'examples/demo_sop.json', start=0.0, end=4.5, output=path / 'out')
            rule_recognizer.run(args)
            report = (path / 'out/report.md').read_text(encoding='utf-8')
            self.assertIn('区域规则', report)
            with (path / 'out/events.csv').open(encoding='utf-8-sig') as handle:
                self.assertIn('rule', {row['status'] for row in csv.DictReader(handle)})
            self.assertTrue((path / 'out/region_dwell.csv').is_file())
            with self.assertRaisesRegex(ValueError, '已有结果'):
                rule_recognizer.run(args)

    def test_script_requires_confirmed_regions(self):
        import app.recognition.rule_recognizer as rule_recognizer
        args = SimpleNamespace(video=None, tracks=None, regions=ROOT / 'config/regions.json',
                               config=ROOT / 'examples/demo_sop.json', start=None, end=None, output=None)
        with self.assertRaisesRegex(ValueError, '尚未确认'):
            rule_recognizer.run(args)


if __name__ == '__main__':
    unittest.main()
