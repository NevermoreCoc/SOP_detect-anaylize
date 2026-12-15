"""Evaluation metrics and leak guard on synthetic events (not a statement about any model)."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import app.recognition.evaluate_recognition as ev
from app.analysis.sop_analysis import Event, write_events

ROOT = Path(__file__).resolve().parents[1]


def e(start, end, label, status='manual', conf=None, target=None, video='v.mp4'):
    return Event(video, start, end, label, conf, status, target)


class EventScoreTests(unittest.TestCase):
    def test_perfect_match_and_boundary_errors(self):
        truth = [e(0, 2, 11, target='coupling_A'), e(3, 5, 14)]
        pred = [e(0.5, 2, 11, 'predicted', .9), e(3, 5.4, 14, 'predicted', .95)]
        r = ev.score_events(truth, pred)
        marks = next(k for k in r['per_key'] if k['key'] == '11')
        self.assertEqual((marks['matched'], marks['missed'], marks['false_alarms']), (1, 0, 0))
        self.assertAlmostEqual(marks['start_error_max_s'], .5)
        self.assertEqual((marks['target_checked'], marks['target_missing']), (1, 1))

    def test_low_confidence_is_not_counted_and_leaves_time_unknown(self):
        truth = [e(0, 2, 11)]
        r = ev.score_events(truth, [e(0, 2, 11, 'predicted', .4)])
        self.assertEqual(r['per_key'][0]['missed'], 1)
        self.assertAlmostEqual(r['unknown_rate'], 1.0)

    def test_one_prediction_cannot_match_two_truth_events(self):
        truth = [e(0, 1, 14), e(1.2, 2, 14)]
        r = ev.score_events(truth, [e(0, 2, 14, 'predicted', .9)], min_iou=.3)
        k = r['per_key'][0]
        self.assertEqual((k['matched'], k['missed'], k['false_alarms']), (1, 1, 0))

    def test_adapter_compares_atoms_not_model_ids(self):
        adapter = json.loads((ROOT / 'config/adapters/paint_step6_lstm.v1.json').read_text(encoding='utf-8'))
        truth = [e(0, 2, 11, target='coupling_A')]
        pred = [e(0, 2, 12, 'predicted', .9, target='coupling_A')]
        r = ev.score_events(truth, pred, adapter, idle_labels=())
        self.assertEqual(r['per_key'][0]['key'], 'surface.mark/marker')
        self.assertEqual(r['per_key'][0]['matched'], 1)

    def test_wrong_label_is_miss_plus_false_alarm(self):
        r = ev.score_events([e(0, 2, 11)], [e(0, 2, 14, 'predicted', .9)])
        totals = {k['key']: (k['missed'], k['false_alarms']) for k in r['per_key']}
        self.assertEqual(totals, {'11': (1, 0), '14': (0, 1)})
        self.assertAlmostEqual(r['unknown_rate'], 0.0)


class LeakGuardTests(unittest.TestCase):
    def test_recorded_hash_and_recorded_path_both_detected(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            video = folder / 'copy_of_training.mp4'
            video.write_bytes(b'same frames')
            sha = ev.file_sha256(video)
            (folder / 'a.json').write_text(json.dumps({'source_video_sha256': sha}), encoding='utf-8')
            (folder / 'b.json').write_text(json.dumps({'meta': {'source_video': str(video)},
                                                       'other_video': str(folder / 'gone.mp4')}), encoding='utf-8')
            found, unresolved = ev.lineage_fingerprints([folder / 'a.json', folder / 'b.json'])
            self.assertIn(sha, found)
            self.assertEqual(unresolved, [str(folder / 'gone.mp4')])

    def run_eval(self, folder, role, lineage_payload, purpose='test'):
        video = folder / 'eval.mp4'
        video.write_bytes(b'evaluation frames')
        videos = [{'sha256': ev.file_sha256(video), 'path': str(video), 'source': 'cam', 'purpose': purpose}] if purpose else []
        (folder / 'registry.json').write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': videos}),
                                              encoding='utf-8')
        (folder / 'lineage.json').write_text(json.dumps(lineage_payload(video)), encoding='utf-8')
        write_events(folder / 'truth.csv', [e(0, 2, 2, target='coupling_A', video=str(video))])
        write_events(folder / 'pred.csv', [e(0, 2, 2, 'predicted', .9, video=str(video))])
        args = SimpleNamespace(truth=folder / 'truth.csv', predictions=folder / 'pred.csv', video=video,
                               config=ROOT / 'config/sop.json', adapter=None, cycles=None, start=None, end=None,
                               min_iou=.3, role=role, lineage=[str(folder / 'lineage.json')], output=folder / 'out',
                               registry=folder / 'registry.json')
        return ev.run(args)

    def test_training_video_cannot_be_reported_as_acceptance(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, '不能作为独立验收'):
                self.run_eval(Path(folder), 'acceptance', lambda v: {'source_video': str(v)})

    def test_unseen_video_can_be_acceptance(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            result = self.run_eval(folder, 'acceptance', lambda v: {'source_video_sha256': '0' * 64})
            self.assertFalse(result['leak_check']['leaked'])
            self.assertIn('独立验收', (folder / 'out/report.md').read_text(encoding='utf-8'))
            self.assertIn('登记用途：测试', result['leak_check']['message'])

    def test_acceptance_needs_a_recording_registered_for_testing(self):
        unseen = lambda v: {'source_video_sha256': '0' * 64}  # noqa: E731
        for purpose, said in (('training', '训练'), ('tuning', '调参'), (None, '未登记')):
            with tempfile.TemporaryDirectory() as folder:
                with self.assertRaisesRegex(ValueError, f'用途是：{said}'):
                    self.run_eval(Path(folder), 'acceptance', unseen, purpose)
        with tempfile.TemporaryDirectory() as folder:
            result = self.run_eval(Path(folder), 'development', unseen, 'training')
            self.assertEqual(result['leak_check']['purpose'], 'training', 'development checks still run, labelled')


class CycleScoreTests(unittest.TestCase):
    def test_false_release_counted(self):
        config = json.loads((ROOT / 'examples/demo_sop.json').read_text(encoding='utf-8'))
        steps = [e(0, 1, 0, video='d'), e(1, 2, 1, video='d'), e(2, 3, 2, video='d'), e(3, 4, 3, video='d')]
        truth = steps[:2] + [e(2, 3, 0, video='d')] + steps[3:]
        pred = [replace_status(x) for x in steps]
        r = ev.score_cycles(truth, pred, config, 'd', [{'cycle': '1', 'start_s': 0, 'end_s': 4}])
        self.assertEqual((r['false_release'], r['false_alarm']), (1, 0))


def replace_status(event):
    return Event(event.source_video, event.start_s, event.end_s, event.label, .9, 'predicted')


if __name__ == '__main__':
    unittest.main()
