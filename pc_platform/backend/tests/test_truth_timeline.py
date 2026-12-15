"""Truth timelines: contiguous step segments ending at each completion, drafted from a run, saved by version, scored."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import app.configs as sop_configs
import app.video.video_registry as video_registry
from app.video.truth_timeline import (TruthStore, check_targets, compare, completions, draft_from_observations, drafts, normalize, order_similarity,
                            row_errors)

WINDOW = {'start_s': 0.0, 'end_s': 100.0}
CHECKS = {'dip': {'title': '6 蘸漆', 'targets': []},
          'mark': {'title': '6 接头标记', 'targets': ['coupling_A', 'coupling_B']}}
SHA = 'ab' * 32


def obs(id, check, start, end, target=None, options=(), decision='candidate', status='candidate'):
    return {'id': id, 'check': check, 'start_s': start, 'end_s': end, 'target': target, 'targetOptions': list(options),
            'decision': decision, 'status': status}


def seg(check, start, end, target=None, occluded=False):
    return {'check': check, 'target': target, 'start_s': start, 'end_s': end, 'occluded': occluded}


class RowTests(unittest.TestCase):
    def test_marked_steps_may_leave_gaps_but_never_overlap(self):
        good = [seg('dip', 3, 12), seg('mark', 20, 31, 'coupling_A'), seg('dip', 99.95, 100)]
        self.assertEqual(row_errors(good, CHECKS, WINDOW), [], 'gaps are unmarked time; 0.05 s is the shortest row')
        errors = row_errors([seg('dip', -1, 12), seg('nope', 12, 20), seg('mark', 19, 30, 'indicator'),
                             seg('dip', 30, 30), seg('mark', 40, 101)], CHECKS, WINDOW)
        self.assertEqual(len(errors), 6, errors)
        self.assertIn('须在 0～100 秒之内', errors[0])
        self.assertIn("没有检查项 'nope'", errors[1])
        self.assertIn('与上一行（到 20 秒）重叠', errors[2])
        self.assertIn('不属于该检查项', errors[3])
        self.assertIn('完成须晚于开始', errors[4])
        self.assertIn('须在 0～100 秒之内', errors[5])
        self.assertEqual(row_errors([], CHECKS, WINDOW), ['还没有标任何工步'])

    def test_normalize_sorts_rounds_and_drops_unknown_keys(self):
        rows = normalize([seg('mark', 10.123, 20), seg('dip', 0, 5),
                          {'check': 'dip', 'target': '', 'start_s': 5, 'end_s': 8, 'occluded': 1, 'x': 1, 'note': ' a '}])
        self.assertEqual([(r['check'], r['start_s'], r['end_s']) for r in rows],
                         [('dip', 0, 5), ('dip', 5, 8), ('mark', 10.12, 20)])
        self.assertEqual(rows[1], {'check': 'dip', 'target': None, 'start_s': 5, 'end_s': 8, 'occluded': True, 'note': 'a'})

    def test_check_targets_from_recipe_and_binding(self):
        recipe, binding = sop_configs.load('recipes', 'oil-tank'), sop_configs.load('bindings', 'oil-tank-station40-reference')
        checks = check_targets(recipe, binding)
        self.assertEqual(checks['mark-couplings']['targets'], ['coupling_A', 'coupling_B'])
        self.assertTrue(checks['dip']['title'].startswith('6 '))


class DraftTests(unittest.TestCase):
    def test_each_completion_drafts_its_recognized_span_and_the_rest_is_unmarked(self):
        rows = draft_from_observations([
            obs('d1', 'dip', 10, 11), obs('d2', 'dip', 11.2, 12),           # 0.2 s apart: one dip, 10 to 12
            obs('m1', 'mark', 30, 31, options=['coupling_B']),               # a single option is the target
            obs('m2', 'mark', 30.5, 31.8, target='coupling_A'),              # done under 1 s later: dropped
            obs('d3', 'dip', 40, 41),                                         # the same step after another one is new
            obs('x', 'dip', 50, 51, decision='rejected'),
            obs('y', None, 60, 61)], WINDOW)
        self.assertEqual([(r['check'], r['target'], r['start_s'], r['end_s']) for r in rows],
                         [('dip', None, 10, 12), ('mark', 'coupling_B', 30, 31), ('dip', None, 40, 41)])
        self.assertEqual(row_errors(rows, CHECKS, WINDOW), [])

    def test_back_to_back_reports_of_one_step_draft_as_one_done_at_the_last(self):
        noisy = [obs('a', 'dip', 10, 11), obs('b', 'dip', 14, 15), obs('c', 'dip', 18, 19),
                 obs('m', 'mark', 18.5, 31, target='coupling_A'), obs('e', 'dip', 40, 41), obs('f', 'dip', 50, 51)]
        shape = lambda rows: [(r['check'], r['start_s'], r['end_s']) for r in rows]  # noqa: E731
        self.assertEqual(shape(draft_from_observations(noisy, WINDOW)),
                         [('dip', 10, 19), ('mark', 19, 31), ('dip', 40, 51)], 'an overlapping span starts where the last ends')
        self.assertEqual(shape(draft_from_observations(noisy, WINDOW, 'sequence')),
                         [('mark', 18.5, 31), ('dip', 50, 51)], 'one segment per step, at its last')
        self.assertEqual(draft_from_observations(noisy, WINDOW, 'blank'), [])
        self.assertEqual(draft_from_observations([], WINDOW), [])
        self.assertEqual(set(drafts(noisy, WINDOW)), {'recognized', 'sequence', 'blank'})
        with self.assertRaises(ValueError):
            draft_from_observations(noisy, WINDOW, 'other')

    def test_completions_outside_the_window_are_left_out(self):
        self.assertEqual([c['ids'] for c in completions([obs('a', 'dip', 95, 105), obs('b', 'dip', 1, 2)], WINDOW)],
                         [['b']])


class CompareTests(unittest.TestCase):
    def test_completion_times_match_inside_the_segment_or_just_after(self):
        truth = normalize([seg('dip', 0, 12), seg('dip', 12, 22), seg('mark', 22, 32, 'coupling_A'),
                           seg('mark', 32, 42, 'coupling_B', occluded=True)])
        result = compare(truth, [obs('a', 'dip', 10, 12.5),                       # 0.5 s late: matches the first dip
                                 obs('b', 'dip', 50, 51),                         # in unmarked time: a false alarm
                                 obs('c', 'mark', 30, 31.5, options=['coupling_A', 'coupling_B']),
                                 obs('d', 'mark', 33, 34, decision='outside')], WINDOW)
        dip, mark = result['perCheck']['dip'], result['perCheck']['mark']
        self.assertEqual((dip['truth'], dip['detected'], dip['matched']), (2, 2, 1))
        self.assertEqual([r['end_s'] for r in dip['missed']], [22])
        self.assertEqual([(e['ids'], e['during']) for e in dip['extra']], [(['b'], None)])
        self.assertEqual(dip['errors_s'], [0.5])
        self.assertEqual(mark['errors_s'], [-0.5], 'a target option compatible with the truth matches')
        self.assertEqual([r['target'] for r in mark['missedOccluded']], ['coupling_B'])
        self.assertEqual(mark['missed'], [])
        totals = result['totals']
        self.assertEqual((totals['truth'], totals['truthVisible'], totals['matchedVisible']), (4, 3, 2))
        self.assertAlmostEqual(totals['recall'], 2 / 3)
        self.assertAlmostEqual(totals['precision'], 2 / 3)
        self.assertEqual((totals['medianError_s'], totals['maxError_s']), (0.5, 0.5))

    def test_review_unavailable_and_false_alarm_rates(self):
        truth = normalize([seg('dip', 0, 10), seg('dip', 10, 20), seg('inspect', 20, 30)])
        result = compare(truth, [obs('a', 'dip', 8, 10, status='accepted'), obs('b', 'dip', 18, 20),
                                 obs('c', 'dip', 50, 51)], WINDOW, recognizable={'dip'})
        self.assertEqual((result['perCheck']['dip']['needsReview'], result['perCheck']['inspect']['unavailable']), (1, 1))
        totals = result['totals']
        self.assertEqual((totals['reviewRate'], totals['falseAlarms']), (0.5, 1), 'one of two matches is only a candidate')
        self.assertAlmostEqual(totals['unavailableRate'], 1 / 3, msg='the inspection has no recognition at all')
        self.assertIsNone(compare(truth, [], WINDOW)['totals']['unavailableRate'], 'unknown without the recognizable set')

    def test_system_f1_mean_delay_and_order_similarity(self):
        truth = normalize([seg('wipe', 0, 10), seg('dip', 10, 20), seg('mark', 20, 30)])
        result = compare(truth, [obs('a', 'wipe', 8, 11), obs('b', 'dip', 15, 19), obs('c', 'dip', 19.2, 19.5),
                                 obs('d', 'mark', 40, 41)], WINDOW)['totals']
        self.assertEqual((result['matched'], result['detected']), (2, 3), 'the two dip pieces are one completion')
        self.assertAlmostEqual(result['f1'], 2 * 2 / (3 + 3))
        self.assertEqual(result['meanDelay_s'], 0.25, 'wipe 1 s late, dip 0.5 s early')
        self.assertEqual(result['orderSimilarity'], 1.0, 'mark is late but the order is still wipe, dip, mark')
        self.assertEqual(order_similarity(['wipe', 'dip', 'mark'], ['dip', 'wipe', 'mark']), round(1 - 2 / 3, 3))
        self.assertEqual(order_similarity(['wipe', 'dip'], ['wipe', 'wipe', 'dip', 'extra']), 0.667, 'repeats merge, extras count')
        self.assertIsNone(order_similarity([], []))
        self.assertEqual(compare(truth, [], WINDOW)['totals']['orderSimilarity'], 0.0)

    def test_too_late_or_before_the_segment_is_not_a_match(self):
        truth = normalize([seg('dip', 10, 20)])
        late = compare(truth, [obs('a', 'dip', 19, 21.5)], WINDOW)['perCheck']['dip']
        early = compare(truth, [obs('a', 'dip', 5, 9)], WINDOW)['perCheck']['dip']
        self.assertEqual((late['matched'], early['matched']), (0, 0))
        self.assertEqual(early['extra'][0]['during'], None, 'before the marked start is unmarked time')
        self.assertIsNone(late['medianError_s'])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = TruthStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_versions_are_appended_and_based_on_the_latest(self):
        first_window = {'start_s': 0, 'end_s': 50}
        rows = [seg('dip', 2, 12), seg('mark', 30, 45, 'coupling_A')]
        with self.assertRaisesRegex(ValueError, '姓名'):
            self.store.save(SHA, 'oil-tank', 4, first_window, rows, CHECKS, '', None)
        with self.assertRaisesRegex(ValueError, '不能基于旧版本'):
            self.store.save(SHA, 'oil-tank', 4, first_window, rows, CHECKS, '张三', 1)
        with self.assertRaisesRegex(ValueError, '还没有标任何工步'):
            self.store.save(SHA, 'oil-tank', 4, first_window, [], CHECKS, '张三', None)
        first = self.store.save(SHA, 'oil-tank', 4, first_window, rows, CHECKS, '张三', None, run_id='r1')
        self.assertEqual((first['version'], first['basedOn'], first['fromRun'], first['schemaVersion']),
                         (1, None, 'r1', 'sop.truth.v3'))
        with self.assertRaisesRegex(ValueError, '更新的版本 v1'):
            self.store.save(SHA, 'oil-tank', 4, first_window, rows, CHECKS, '李四', None)
        # A later review of an overlapping window replaces it there and keeps the earlier part, cut at its edge.
        second = self.store.save(SHA, 'oil-tank', 4, {'start_s': 40, 'end_s': 100},
                                 [seg('dip', 50, 61)], CHECKS, '李四', 1)
        self.assertEqual(second['reviewed'], [{'start_s': 0, 'end_s': 100}])
        self.assertEqual([(r['check'], r['start_s'], r['end_s']) for r in second['rows']],
                         [('dip', 2, 12), ('mark', 30, 40), ('dip', 50, 61)], 'the old mark is cut at the new window')
        self.assertEqual(self.store.versions(SHA, 'oil-tank'), [1, 2])
        self.assertEqual(self.store.read(SHA, 'oil-tank', 1)['rows'][-1]['end_s'], 45, 'old versions stay as written')
        self.assertTrue((self.tmp / SHA[:16] / 'oil-tank' / 'v2.json').read_bytes().endswith(b'}\n'))

    def test_rejects_unsafe_names(self):
        with self.assertRaises(ValueError):
            self.store.folder('../x', 'oil-tank')
        with self.assertRaises(ValueError):
            self.store.folder(SHA, '../oil')
        self.assertIsNone(self.store.read(SHA, 'oil-tank'))


class TruthApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.storage import Store
        from app.api import create_app
        from tests.test_platform_runs import FakeExtractor, make_video
        self.tmp = Path(tempfile.mkdtemp())
        make_video(self.tmp / 'clip.avi')
        registry = self.tmp / 'registry.json'
        registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.sha = video_registry.register(self.tmp / 'clip.avi', 'station40-camera', '测试', path=registry, purpose='training')['sha256']
        app = create_app(Store(self.tmp / 'platform_data'), registry=registry, extractor=FakeExtractor(),
                         truth=TruthStore(self.tmp / 'truth'))
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_draft_save_and_compare_over_http(self):
        run_id = self.client.post('/api/runs', json={'recipeId': 'oil-tank', 'bindingId': 'oil-tank-station40-reference',
                                                     'videoSha256': self.sha, 'start_s': 0, 'end_s': 3}).json()['id']
        for _ in range(300):
            if self.client.get(f'/api/runs/{run_id}').json()['run']['status'] in ('done', 'failed'):
                break
            time.sleep(.1)
        view = self.client.get(f'/api/runs/{run_id}/truth').json()
        self.assertIsNone(view['truth'])
        self.assertEqual(view['versions'], [])
        self.assertEqual(view['draft'][0]['check'], 'dip', 'the synthetic dip is drafted')
        self.assertEqual(view['drafts']['recognized'], view['draft'])
        self.assertEqual(view['drafts']['blank'], [])
        bad = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': [], 'by': '张三', 'basedOn': None})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('还没有标任何工步', bad.json()['error'])
        saved = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': view['draft'], 'by': '张三', 'basedOn': None}).json()
        self.assertEqual(saved['versions'], [1])
        self.assertEqual(saved['truth']['by'], '张三')
        self.assertEqual(saved['compare']['perCheck']['dip']['matched'], 1)
        self.assertTrue((self.tmp / 'truth' / self.sha[:16] / 'oil-tank' / 'v1.json').exists())
        stale = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': view['draft'], 'by': '张三', 'basedOn': None})
        self.assertEqual(stale.status_code, 400)


if __name__ == '__main__':
    unittest.main()
