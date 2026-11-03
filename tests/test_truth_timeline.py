"""Reviewed step timelines: drafting from a run, validation, versioned saves and scoring recognition against them."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import sop_configs
import video_registry
from truth_timeline import TruthStore, check_targets, compare, draft_from_observations, normalize, row_errors

WINDOW = {'start_s': 0.0, 'end_s': 100.0}
CHECKS = {'dip': {'title': '6 蘸漆', 'targets': []},
          'mark': {'title': '6 接头标记', 'targets': ['coupling_A', 'coupling_B']}}
SHA = 'ab' * 32


def obs(id, check, start, end, target=None, options=(), decision='candidate', status='candidate'):
    return {'id': id, 'check': check, 'start_s': start, 'end_s': end, 'target': target, 'targetOptions': list(options),
            'decision': decision, 'status': status}


class RowTests(unittest.TestCase):
    def test_errors_name_the_row_and_the_problem(self):
        rows = [{'check': 'dip', 'start_s': 1, 'end_s': 2},
                {'check': 'nope', 'start_s': 1, 'end_s': 2},
                {'check': 'dip', 'start_s': 5, 'end_s': 5},
                {'check': 'mark', 'start_s': 90, 'end_s': 101, 'target': 'coupling_A'},
                {'check': 'mark', 'start_s': 3, 'end_s': 4, 'target': 'indicator'},
                {'check': 'dip', 'start_s': 'x', 'end_s': 2}]
        errors = row_errors(rows, CHECKS, WINDOW)
        self.assertEqual(len(errors), 5)
        self.assertIn('第2行', errors[0])
        self.assertIn('结束须晚于开始', errors[1])
        self.assertIn('超出时间段', errors[2])
        self.assertIn('不属于该检查项', errors[3])
        self.assertIn('秒数', errors[4])

    def test_normalize_rounds_sorts_and_drops_extra_keys(self):
        rows = normalize([{'check': 'mark', 'target': '', 'start_s': 3.14159, 'end_s': 4, 'x': 1},
                          {'check': 'dip', 'start_s': 1, 'end_s': 2, 'occluded': 1, 'note': ' 看不清 '}])
        self.assertEqual(rows[0], {'check': 'dip', 'target': None, 'start_s': 1, 'end_s': 2, 'occluded': True, 'note': '看不清'})
        self.assertEqual(rows[1]['start_s'], 3.14)
        self.assertIsNone(rows[1]['target'])

    def test_check_targets_from_recipe_and_binding(self):
        recipe, binding = sop_configs.load('recipes', 'oil-tank'), sop_configs.load('bindings', 'oil-tank-station40-reference')
        checks = check_targets(recipe, binding)
        self.assertEqual(checks['mark-couplings']['targets'], ['coupling_A', 'coupling_B'])
        self.assertTrue(checks['dip']['title'].startswith('6 '))


class DraftTests(unittest.TestCase):
    def test_draft_merges_close_occurrences_and_skips_non_occurrences(self):
        rows = draft_from_observations([
            obs('d1', 'dip', 10, 11), obs('d2', 'dip', 11.2, 12),           # 0.2 s apart: one dip
            obs('d3', 'dip', 20, 21),
            obs('m1', 'mark', 30, 31, options=['coupling_B']),              # a single option is the target
            obs('m2', 'mark', 30.5, 32, target='coupling_A'),               # another target is another row
            obs('x', 'dip', 40, 41, decision='rejected'),
            obs('y', None, 50, 51),
            obs('z', 'dip', -5, 2)], WINDOW)                                 # clipped to the window
        self.assertEqual([(r['check'], r['target'], r['start_s'], r['end_s']) for r in rows],
                         [('dip', None, 0.0, 2.0), ('dip', None, 10, 12), ('dip', None, 20, 21),
                          ('mark', 'coupling_B', 30, 31), ('mark', 'coupling_A', 30.5, 32)])


class CompareTests(unittest.TestCase):
    def test_matches_misses_extras_and_occluded(self):
        truth = normalize([{'check': 'dip', 'start_s': 10, 'end_s': 12},
                           {'check': 'dip', 'start_s': 20, 'end_s': 22},
                           {'check': 'mark', 'target': 'coupling_A', 'start_s': 30, 'end_s': 32},
                           {'check': 'mark', 'target': 'coupling_B', 'start_s': 40, 'end_s': 42, 'occluded': True},
                           {'check': 'dip', 'start_s': 200, 'end_s': 201}])          # outside the window
        result = compare(truth, [obs('a', 'dip', 10.5, 12.5), obs('b', 'dip', 50, 51),
                                 obs('c', 'mark', 30, 31.8, options=['coupling_A', 'coupling_B']),
                                 obs('d', 'mark', 33, 34, decision='outside')], WINDOW)
        dip, mark = result['perCheck']['dip'], result['perCheck']['mark']
        self.assertEqual((dip['truth'], dip['detected'], dip['matched']), (2, 2, 1))
        self.assertEqual([r['start_s'] for r in dip['missed']], [20])
        self.assertEqual([e['id'] for e in dip['extra']], ['b'])
        self.assertEqual((dip['startError_s'], dip['endError_s']), (0.5, 0.5))
        self.assertEqual(mark['matched'], 1, 'a target option compatible with the truth row matches')
        self.assertEqual([r['target'] for r in mark['missedOccluded']], ['coupling_B'])
        self.assertEqual(mark['missed'], [])
        totals = result['totals']
        self.assertEqual((totals['truth'], totals['truthVisible'], totals['matchedVisible']), (4, 3, 2))
        self.assertAlmostEqual(totals['recall'], 2 / 3)
        self.assertAlmostEqual(totals['precision'], 2 / 3)

    def test_low_overlap_is_not_a_match(self):
        result = compare(normalize([{'check': 'dip', 'start_s': 10, 'end_s': 20}]), [obs('a', 'dip', 19, 25)], WINDOW)
        self.assertEqual(result['perCheck']['dip']['matched'], 0)
        self.assertIsNone(result['perCheck']['dip']['startError_s'])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = TruthStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_versions_are_appended_and_based_on_the_latest(self):
        rows = [{'check': 'dip', 'start_s': 10, 'end_s': 12}]
        with self.assertRaisesRegex(ValueError, '姓名'):
            self.store.save(SHA, 'oil-tank', 4, {'start_s': 0, 'end_s': 50}, rows, CHECKS, '', None)
        with self.assertRaisesRegex(ValueError, '不能基于旧版本'):
            self.store.save(SHA, 'oil-tank', 4, {'start_s': 0, 'end_s': 50}, rows, CHECKS, '张三', 1)
        first = self.store.save(SHA, 'oil-tank', 4, {'start_s': 0, 'end_s': 50}, rows, CHECKS, '张三', None, run_id='r1')
        self.assertEqual((first['version'], first['basedOn'], first['fromRun']), (1, None, 'r1'))
        with self.assertRaisesRegex(ValueError, '更新的版本 v1'):
            self.store.save(SHA, 'oil-tank', 4, {'start_s': 0, 'end_s': 50}, rows, CHECKS, '李四', None)
        # A later review of another window keeps the rows outside it.
        second = self.store.save(SHA, 'oil-tank', 4, {'start_s': 40, 'end_s': 100},
                                 [{'check': 'dip', 'start_s': 60, 'end_s': 61}], CHECKS, '李四', 1)
        self.assertEqual(second['window'], {'start_s': 0, 'end_s': 100})
        self.assertEqual([r['start_s'] for r in second['rows']], [10, 60])
        self.assertEqual(self.store.versions(SHA, 'oil-tank'), [1, 2])
        self.assertEqual(self.store.read(SHA, 'oil-tank', 1)['rows'][0]['start_s'], 10, 'old versions stay as written')
        self.assertTrue((self.tmp / SHA[:16] / 'oil-tank' / 'v2.json').read_bytes().endswith(b'}\n'))
        with self.assertRaisesRegex(ValueError, '超出时间段'):
            self.store.save(SHA, 'oil-tank', 4, {'start_s': 40, 'end_s': 100},
                            [{'check': 'dip', 'start_s': 10, 'end_s': 11}], CHECKS, '李四', 2)

    def test_rejects_unsafe_names(self):
        with self.assertRaises(ValueError):
            self.store.folder('../x', 'oil-tank')
        with self.assertRaises(ValueError):
            self.store.folder(SHA, '../oil')
        self.assertIsNone(self.store.read(SHA, 'oil-tank'))


class TruthApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from prototype_sop.platform_store import Store
        from prototype_sop.server import create_app
        from tests.test_platform_runs import FakeExtractor, make_video
        self.tmp = Path(tempfile.mkdtemp())
        make_video(self.tmp / 'clip.avi')
        registry = self.tmp / 'registry.json'
        registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.sha = video_registry.register(self.tmp / 'clip.avi', 'station40-camera', '测试', path=registry)['sha256']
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
        self.assertIn('dip', [r['check'] for r in view['draft']], 'the synthetic dip seeds the draft')
        bad = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': [{'check': 'dip', 'start_s': 1, 'end_s': 9}],
                                                                  'by': '张三', 'basedOn': None})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('超出时间段', bad.json()['error'])
        saved = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': view['draft'], 'by': '张三', 'basedOn': None}).json()
        self.assertEqual(saved['versions'], [1])
        self.assertEqual(saved['truth']['by'], '张三')
        self.assertEqual(saved['compare']['perCheck']['dip']['matched'], saved['compare']['perCheck']['dip']['truth'])
        self.assertTrue((self.tmp / 'truth' / self.sha[:16] / 'oil-tank' / 'v1.json').exists())
        stale = self.client.post(f'/api/runs/{run_id}/truth', json={'rows': [], 'by': '张三', 'basedOn': None})
        self.assertEqual(stale.status_code, 400)


if __name__ == '__main__':
    unittest.main()
