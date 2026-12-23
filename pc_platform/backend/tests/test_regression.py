"""Regression comparison: comparing two runs, shadow runs of drafts, the regression set flow through the service."""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import app.configs as sop_configs
import app.video.video_registry as video_registry
from app.runs import regression, compare as run_compare
from app.storage import Store
from tests.test_platform_runs import FakeExtractor, make_video

RECIPE_ID, BINDING_ID = 'oil-tank', 'oil-tank-station40-reference'


def run(run_id, window=(0.0, 10.0), shadow=None, recipe_version=4):
    return {'id': run_id, 'video': {'sha256': 'v', 'purpose': 'training'}, 'recipe': {'id': 'r', 'version': recipe_version},
            'binding': {'id': 'b', 'version': 3}, 'window': {'start_s': window[0], 'end_s': window[1]},
            **({'shadow': shadow} if shadow else {})}


def node(check, state, done_at=None, target=None):
    return {'check': check, 'target': target, 'name': check, 'state': state, 'kernelStatus': 'x', 'completedAt': done_at}


def obs(oid, check, start, end, target=None):
    return {'id': oid, 'check': check, 'start_s': start, 'end_s': end, 'target': target}


def side(r, nodes, observations, states, status='INDETERMINATE', issues=()):
    times = [round(0.1 * k, 1) for k in range(len(next(iter(states.values()))))]
    return {'run': r, 'judgment': {'status': status, 'nodes': nodes, 'issues': list(issues)},
            'observations': observations, 'frames': {'times': times, 'states': states}}


class CompareTests(unittest.TestCase):
    def test_nodes_observations_frames_and_issues(self):
        a = side(run('A'), [node('dip', 'candidate', 1.0), node('mark', 'idle'), node('tighten', 'done', 2.0, 'A')],
                 [obs('dip-1', 'dip', 0.5, 1.0), obs('mark-1', 'mark', 0.2, 0.4)],
                 {'dip': '0011110000', 'mark': '0110000000'}, issues=[{'type': 'missing_step', 'label': 'x', 'message': 'm'}])
        b = side(run('B', shadow={'label': '草稿', 'basis': 'v4'}),
                 [node('dip', 'candidate', 1.2), node('mark', 'candidate', 0.6), node('tighten', 'done', 2.1, 'A')],
                 [obs('dip-1', 'dip', 0.6, 1.1), obs('mark-1', 'mark', 0.2, 0.4), obs('mark-2', 'mark', 0.7, 0.9)],
                 {'dip': '001111?000', 'mark': '0110001100', 'new': '1111111111'}, status='FAIL')
        result = run_compare.compare(a, b)
        self.assertEqual((result['a']['label'], result['b']['label']), ('工艺 v4 · 工位绑定 v3', '草稿'))
        rows = {n['check']: n for n in result['nodes']}
        self.assertIsNone(rows['dip']['change'], 'a completion 0.2 s later is within tolerance')
        self.assertEqual(rows['dip']['shift_s'], 0.2)
        self.assertEqual((rows['mark']['change'], rows['mark']['direction']), ('state', 'more'))
        self.assertIsNone(rows['tighten']['change'])
        found = {o['check']: o for o in result['observations']}
        self.assertEqual([m['a'] for m in found['dip']['matched']], ['dip-1'])
        self.assertEqual(found['dip']['matched'][0]['startShift_s'], 0.1)
        self.assertEqual([o['id'] for o in found['mark']['onlyB']], ['mark-2'])
        frames = {f['check']: f for f in result['frames']}
        self.assertEqual(frames['dip']['becameUnknown'], 1)
        self.assertEqual(frames['dip']['knownAgreement'], 1.0, 'unknown frames are left out of the known agreement')
        self.assertEqual(frames['dip']['agreement'], 0.9)
        self.assertEqual((frames['mark']['falseToTrue'], frames['mark']['knownAgreement']), (2, 0.8))
        self.assertEqual(frames['new']['onlyIn'], 'b')
        self.assertEqual(result['issues']['removed'][0]['type'], 'missing_step')
        s = result['summary']
        self.assertEqual((s['verdictChanged'], s['nodesChanged'], s['moreDone'], s['observationsOnlyB']), (True, 1, 1, 1))
        self.assertEqual(s['lowestAgreement'], {'check': 'mark', 'knownAgreement': 0.8})
        self.assertFalse(s['identical'])

    def test_identical_runs_and_refusals(self):
        a = side(run('A'), [node('dip', 'done', 1.0)], [obs('dip-1', 'dip', 0.5, 1.0)], {'dip': '0110'})
        b = side(run('B', recipe_version=5), [node('dip', 'done', 1.3)], [obs('dip-1', 'dip', 0.5, 1.0)], {'dip': '0110'})
        self.assertTrue(run_compare.compare(a, b)['summary']['identical'])
        b['judgment']['nodes'][0]['completedAt'] = 2.0
        self.assertEqual(run_compare.compare(a, b)['nodes'][0]['change'], 'time')
        other = copy.deepcopy(b)
        other['run']['video']['sha256'] = 'w'
        with self.assertRaisesRegex(ValueError, '同一段录像'):
            run_compare.compare(a, other)
        apart = copy.deepcopy(b)
        apart['run']['window'] = {'start_s': 20.0, 'end_s': 30.0}
        with self.assertRaisesRegex(ValueError, '没有重叠'):
            run_compare.compare(a, apart)
        late = copy.deepcopy(b)
        late['run']['window'] = {'start_s': 0.2, 'end_s': 10.0}
        result = run_compare.compare(a, late)
        self.assertTrue(result['windowsDiffer'])
        self.assertEqual(result['frames'][0]['frames'], 2, 'frames are compared on the shared window only')


class DeletedRunTests(unittest.TestCase):
    def test_regression_report_tolerates_deleted_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 'platform_data')
            regressions = regression.Regressions(store.root)
            record = regressions.create({
                'by': '张三', 'recipeId': 'r', 'baseline': {'label': 'a'}, 'candidate': {'label': 'b'},
                'cases': [{'case': {'id': 'c', 'start_s': 0, 'end_s': 1}, 'baselineRun': 'gone-a',
                           'candidateRun': 'gone-b', 'reused': [False, False]}]})
            result = regression.report(regressions, store, record['id'], lambda *args: None)
            self.assertTrue(result['missing'])
            self.assertFalse(result['finished'])
            self.assertEqual(result['cases'][0]['status'],
                             {'baselineRun': {'status': 'missing'}, 'candidateRun': {'status': 'missing'}})
            self.assertIn('已删除', regression.summary_line(result))


class WindowsLockTests(unittest.TestCase):
    def test_reads_and_replaces_retry_while_another_thread_holds_the_file(self):
        from app import storage as platform_store
        calls = []

        def busy_twice():
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError('in use')
            return 'ok'
        self.assertEqual(platform_store.windows_retry(busy_twice, pause=0), 'ok')
        with self.assertRaises(PermissionError):
            platform_store.windows_retry(lambda: (_ for _ in ()).throw(PermissionError('stuck')), attempts=3, pause=0)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        self.tmp = Path(tempfile.mkdtemp())
        make_video(self.tmp / 'clip.avi')
        self.registry = self.tmp / 'registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.sha = video_registry.register(self.tmp / 'clip.avi', 'station40-camera', '测试', path=self.registry,
                                           purpose='training')['sha256']
        self.set_path = self.tmp / 'set.json'
        self.set_path.write_text(json.dumps({'schemaVersion': regression.SCHEMA, 'cases': [
            {'id': 'clip', 'recipeId': RECIPE_ID, 'bindingId': BINDING_ID, 'videoSha256': self.sha,
             'start_s': 0.0, 'end_s': 3.0, 'intervalS': 0.1, 'cycleStartObserved': True}]}), encoding='utf-8')
        self.extractor = FakeExtractor()
        self.app = create_app(Store(self.tmp / 'platform_data'), registry=self.registry, extractor=self.extractor,
                              regression_set=self.set_path, lineage_files=None)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def finish(self, regression_id):
        for _ in range(600):
            result = self.client.get(f'/api/regressions/{regression_id}').json()
            if result['finished']:
                return result
            import time
            time.sleep(0.05)
        self.fail('回归对比没有完成')

    def test_a_draft_runs_as_a_shadow_and_is_compared_with_the_published_configs(self):
        start = lambda: self.client.post('/api/regressions', json={'recipeId': RECIPE_ID, 'candidate': 'draft', 'by': '张三'})  # noqa: E731
        self.assertIn('都没有草稿', start().json()['error'])
        recipe = sop_configs.load('recipes', RECIPE_ID)
        self.client.put(f'/api/configs/recipes/{RECIPE_ID}/draft', json=recipe)
        self.assertIn('完全相同', start().json()['error'])
        draft = copy.deepcopy(recipe)
        dip = next(c for card in draft['cards'] for c in card['checks'] if c['id'] == 'dip')
        dip['recognition']['frame'].insert(0, {'held': {'allOf': ['pen']}})   # no hands in the facts: never held
        self.client.put(f'/api/configs/recipes/{RECIPE_ID}/draft', json=draft)
        response = start()
        self.assertEqual(response.status_code, 200, response.text)
        record = response.json()
        self.assertTrue(record['candidate']['draft'])
        self.assertIn('草稿（工艺有改动', record['candidate']['label'])
        result = self.finish(record['id'])
        [case] = result['cases']
        comparison = case['comparison']
        self.assertTrue(comparison['b']['shadow'])
        self.assertFalse(comparison['summary']['identical'])
        dip_frames = next(f for f in comparison['frames'] if f['check'] == 'dip')
        self.assertGreater(dip_frames['trueToFalse'] + dip_frames['becameUnknown'], 0)
        dip_node = next(n for n in comparison['nodes'] if n['check'] == 'dip')
        self.assertEqual(dip_node['change'], 'state')
        self.assertEqual(dip_node['direction'], 'less')
        self.assertEqual(sum(len(o['onlyA']) for o in comparison['observations'] if o['check'] == 'dip'), 1)
        self.assertEqual(self.extractor.calls, 1, 'same models: the candidate reuses the cached facts')

        shadow = case['candidateRun']
        refused = self.client.post(f'/api/runs/{shadow}/confirmations',
                                   json={'check': 'dip', 'start_s': 0, 'end_s': 1, 'completed': True, 'by': '张三'})
        self.assertIn('影子运行', refused.json()['error'])
        listed = {r['id']: r for r in self.client.get('/api/runs').json()}
        self.assertTrue(listed[shadow]['shadow']['label'].startswith('草稿'))

        again = start().json()
        self.assertEqual(again['cases'][0]['baselineRun'], case['baselineRun'], 'the published run is reused')
        self.assertEqual(again['cases'][0]['reused'], [True, False])
        listing = self.client.get('/api/regressions').json()
        self.assertEqual(len(listing), 2)
        self.finish(again['id'])
        self.assertIn('检查项变化', self.client.get('/api/regressions').json()[0]['summary'])
        direct = self.client.get('/api/compare', params={'a': case['baselineRun'], 'b': shadow}).json()
        self.assertEqual(direct['summary'], comparison['summary'])

    def test_a_failed_run_is_reported_but_not_cached_so_a_retry_completes_the_comparison(self):
        recipe = sop_configs.load('recipes', RECIPE_ID)
        dip = next(c for card in recipe['cards'] for c in card['checks'] if c['id'] == 'dip')
        dip['recognition']['maxUnknownFrames'] = 3
        self.client.put(f'/api/configs/recipes/{RECIPE_ID}/draft', json=recipe)
        store = self.app.state.store
        original, calls = self.app.state.worker.extractor, []

        def failing_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('模拟中断')
            return original(*args, **kwargs)
        self.app.state.worker.extractor = failing_once
        record = self.client.post('/api/regressions', json={'recipeId': RECIPE_ID, 'candidate': 'draft', 'by': '张三'}).json()
        for _ in range(600):
            result = self.client.get(f'/api/regressions/{record["id"]}').json()
            if result['failed'] and all(s['status'] in ('done', 'failed') for s in result['cases'][0]['status'].values()):
                break
            import time
            time.sleep(0.05)
        self.assertTrue(result['failed'])
        self.assertFalse(result['finished'])
        self.assertIn('重试', self.client.get('/api/regressions').json()[0]['summary'])
        failed = [k for k, s in result['cases'][0]['status'].items() if s['status'] == 'failed']
        for key in failed:
            self.client.post(f'/api/runs/{result["cases"][0][key]}/retry')
        final = self.finish(record['id'])
        self.assertFalse(final['failed'])
        self.assertIn('comparison', final['cases'][0])
        self.assertTrue((store.root / 'regressions' / record['id'] / 'report.json').exists())

    def test_purpose_can_change_but_not_to_test_once_trained_on(self):
        response = self.client.post(f'/api/videos/{self.sha}/purpose', json={'purpose': 'tuning', 'by': '张三'})
        self.assertEqual(response.json()['purpose'], 'tuning')
        response = self.client.post(f'/api/videos/{self.sha}/purpose', json={'purpose': 'test', 'by': '张三'})
        self.assertEqual(response.json()['purpose'], 'test', 'not in any published binding lineage')
        reference = video_registry.load_registry()['videos'][0]['sha256']
        registry = json.loads(self.registry.read_text(encoding='utf-8'))
        registry['videos'].append({'sha256': reference, 'path': 'x.mp4', 'source': 'station40-camera', 'purpose': 'training'})
        self.registry.write_text(json.dumps(registry), encoding='utf-8')
        response = self.client.post(f'/api/videos/{reference}/purpose', json={'purpose': 'test', 'by': '张三'})
        self.assertIn('不能改为测试', response.json()['error'], 'the published models were trained on it')


if __name__ == '__main__':
    unittest.main()
