"""Platform runs end to end on a synthetic recording and synthetic facts (no models, not recognition accuracy)."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

import app.configs as sop_configs
import app.video.video_registry as video_registry
from app.analysis.extract_video_facts import facts_fingerprint
from app.runs import pipeline as run_pipeline
from app.storage import Store

BINDING_ID, RECIPE_ID = 'oil-tank-station40-reference', 'oil-tank'
CAN, DIP = [50, 50, 150, 150], range(10, 15)


def make_video(path, seconds=3, fps=10):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, (200, 200))
    for k in range(seconds * fps):
        frame = np.full((200, 200, 3), 40 + k, np.uint8)
        writer.write(frame)
    writer.release()


class FakeExtractor:
    """Writes facts files for the binding's models: a paint can and one pen dip (hidden tip in the mouth)."""

    def __init__(self):
        self.calls = 0

    def __call__(self, video, binding, start_s, end_s, interval, folder, progress=None):
        self.calls += 1
        lines = {m: [] for m in binding['models']}
        k = 0
        while start_s + k * interval < end_s - 1e-9:
            t = round(start_s + k * interval, 3)
            inside = k in DIP
            pen_box = [90, 30, 110, 90] if inside else [170, 10, 190, 60]
            lines['parts'].append({'source_time_s': t, 'predictions': [
                {'class_name': 'red_paint_can', 'confidence': .9, 'bbox_xyxy': CAN},
                {'class_name': 'paint_pen', 'confidence': .9, 'bbox_xyxy': pen_box}]})
            lines['wrenchHeads'].append({'source_time_s': t, 'predictions': []})
            lines['penKeypoints'].append({'source_time_s': t, 'pen': {
                'cls': 1 if inside else 0, 'box_conf': .9, 'tip': [100, 80, .9] if inside else [180, 20, .9],
                'tail': [100, 20, .9], 'box': pen_box}})
            lines['hands'].append({'source_time_s': t, 'hands': []})
            if progress:
                progress(t)
            k += 1
        for model, rows in lines.items():
            (folder / binding['models'][model]['factsFile']).write_text(
                ''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        meta = {'schemaVersion': 'sop.facts.v1',
                'fingerprint': facts_fingerprint(video_registry.file_sha256(video), binding, interval),
                'videoSha256': video_registry.file_sha256(video), 'start_s': start_s, 'end_s': end_s,
                'interval_s': interval, 'samples': k}
        (folder / 'metadata.json').write_text(json.dumps(meta), encoding='utf-8')
        return k


class PlatformRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = Store(self.tmp / 'platform_data')
        self.video = self.tmp / 'clip.avi'
        make_video(self.video)
        self.registry = self.tmp / 'registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        # Outside the project, so the registry stores an absolute path.
        self.entry = video_registry.register(self.video, 'station40-camera', '测试', path=self.registry, purpose='training')
        self.sha = self.entry['sha256']
        self.extractor = FakeExtractor()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def create(self, **changes):
        args = dict(recipe_id=RECIPE_ID, recipe_version=4, binding_id=BINDING_ID, binding_version=3,
                    video_sha=self.sha, start_s=0, end_s=3, development_trust=['dip'], registry=self.registry)
        args.update(changes)
        return run_pipeline.create_run(self.store, **args)

    def execute(self, **changes):
        run = self.create(**changes)
        run_pipeline.execute(self.store, run['id'], self.extractor)
        return run['id'], json.loads((self.store.run_dir(run['id']) / 'judgment.json').read_text(encoding='utf-8'))

    def test_create_validates_against_registry_and_recipe(self):
        with self.assertRaisesRegex(ValueError, '未登记'):
            self.create(video_sha='0' * 64)
        with self.assertRaisesRegex(ValueError, '时间窗'):
            self.create(end_s=99)
        with self.assertRaisesRegex(ValueError, '开发信任只能用于有识别配置的检查项'):
            self.create(development_trust=['inspect-body'])
        with self.assertRaisesRegex(ValueError, '没有版本'):
            self.create(recipe_version=99)
        run = self.create()
        self.assertEqual((run['status'], run['video']['source'], run['trainingLineage']), ('queued', 'station40-camera', []))
        self.assertEqual(run['recipe']['version'], 4)   # full snapshot of the published version

    def test_execute_recognizes_judges_and_reuses_facts(self):
        run_id, judgment = self.execute()
        run = self.store.read_run(run_id)
        self.assertEqual((run['status'], run['result']['done']), ('done', 1))
        self.assertTrue(self.store.preview_path(self.sha).exists())
        nodes = {n['check']: n for n in judgment['nodes']}
        self.assertEqual(len(nodes), 13)
        self.assertEqual(nodes['dip']['final']['state'], 'done')
        self.assertEqual(nodes['inspect-body']['final']['state'], 'unsupported')
        dip = next(o for o in judgment['observations'] if o['check'] == 'dip')
        self.assertEqual((dip['start_s'], dip['units'], dip['status'], dip['decision']), (1.0, 1, 'development', 'accepted'))
        self.assertTrue(dip['keyframe'] and (self.store.run_dir(run_id) / 'keyframes' / f"{dip['id']}.jpg").exists())
        self.assertEqual([s['text'] for s in judgment['segments']], ['工步6 · 蘸漆（第1次）'])
        self.assertEqual(judgment['timeline'][0]['t'], 0)
        overlays = json.loads((self.store.run_dir(run_id) / 'overlays.json').read_text(encoding='utf-8'))
        self.assertTrue(overlays and all(o['t'] >= 1.0 for o in overlays))
        self.execute()
        self.assertEqual(self.extractor.calls, 1)   # same video, models and window: cached facts

    def test_confirmations_are_append_only_and_rejudge(self):
        run_id, _ = self.execute()
        record, judgment = run_pipeline.add_confirmation(self.store, run_id, 'inspect-body', 0.2, 0.8, True, '张三',
                                                         note='两圈都看了')
        node = next(n for n in judgment['nodes'] if n['check'] == 'inspect-body')
        self.assertEqual((record['n'], node['final']['state']), (1, 'done'))
        manual = next(o for o in judgment['observations'] if o['id'] == 'manual-1')
        self.assertEqual((manual['units'], manual['provider']), (2, '人工确认 · 张三'))
        _, judgment = run_pipeline.revoke_confirmation(self.store, run_id, 1, '李四', '看错了')
        node = next(n for n in judgment['nodes'] if n['check'] == 'inspect-body')
        self.assertEqual(node['final']['state'], 'unsupported')
        self.assertEqual([r['type'] for r in judgment['confirmations']], ['confirm', 'revoke'])
        with self.assertRaisesRegex(ValueError, '已撤销'):
            run_pipeline.revoke_confirmation(self.store, run_id, 1, '李四')

    def test_a_confirmation_can_say_why_it_was_needed(self):
        run_id, _ = self.execute()
        record, judgment = run_pipeline.add_confirmation(self.store, run_id, 'inspect-body', 0.2, 0.8, True, '张三',
                                                         cause='camera')
        self.assertEqual(record['cause'], 'camera')
        self.assertEqual(judgment['causes']['camera'], '画面问题（遮挡、模糊、出画）', 'the page reads the choices from here')
        record, _ = run_pipeline.add_confirmation(self.store, run_id, 'inspect-body', 0.2, 0.8, True, '张三')
        self.assertNotIn('cause', record, 'optional')
        with self.assertRaisesRegex(ValueError, '原因须是'):
            run_pipeline.add_confirmation(self.store, run_id, 'inspect-body', 0.2, 0.8, True, '张三', cause='luck')

    def test_confirmed_step_with_unmet_prerequisite_shows_review(self):
        run_id, _ = self.execute()
        # Indicator mark is manual-only; confirmed, but its tightening prerequisite has no evidence.
        _, judgment = run_pipeline.add_confirmation(self.store, run_id, 'mark-indicator', 2, 2.5, True, '张三')
        node = next(n for n in judgment['nodes'] if n['check'] == 'mark-indicator')
        self.assertEqual(node['final']['state'], 'review')
        _, judgment = run_pipeline.add_confirmation(self.store, run_id, 'tighten-indicator', 0.2, 0.8, True, '张三')
        node = next(n for n in judgment['nodes'] if n['check'] == 'mark-indicator')
        self.assertEqual(node['final']['state'], 'review')   # tightening itself needs the indicator installed first
        _, judgment = run_pipeline.add_confirmation(self.store, run_id, 'install-indicator', 0, 0.2, True, '张三')
        node = next(n for n in judgment['nodes'] if n['check'] == 'mark-indicator')
        self.assertEqual(node['final']['state'], 'done')

    def test_confirmation_needs_target_window_and_name(self):
        run_id, _ = self.execute()
        with self.assertRaisesRegex(ValueError, '请选择具体目标'):
            run_pipeline.add_confirmation(self.store, run_id, 'tighten-couplings', 0, 1, True, '张三')
        with self.assertRaisesRegex(ValueError, '不属于该检查项'):
            run_pipeline.add_confirmation(self.store, run_id, 'tighten-couplings', 0, 1, True, '张三', 'indicator')
        with self.assertRaisesRegex(ValueError, '时间窗'):
            run_pipeline.add_confirmation(self.store, run_id, 'wet-pad', 2, 5, True, '张三')
        with self.assertRaisesRegex(ValueError, '确认人'):
            run_pipeline.add_confirmation(self.store, run_id, 'wet-pad', 0, 1, True, ' ')
        _, judgment = run_pipeline.add_confirmation(self.store, run_id, 'tighten-couplings', 0, 1, False, '张三',
                                                    'coupling_A')
        self.assertEqual(judgment['status'], 'INDETERMINATE')
        self.assertIn('tighten-couplings', {i.get('label') for i in judgment['issues']})

    def test_delete_run_rejects_active_and_removes_only_that_run(self):
        queued = self.create()
        with self.assertRaisesRegex(ValueError, '不能删除'):
            self.store.delete_run(queued['id'])
        self.assertTrue((self.store.root / 'runs' / queued['id']).exists())
        keep_id, _ = self.execute()
        drop_id, _ = self.execute()
        self.store.delete_run(drop_id)
        self.assertFalse((self.store.root / 'runs' / drop_id).exists())
        self.assertNotIn(drop_id, [r['id'] for r in self.store.list_runs()])
        self.assertIn(keep_id, [r['id'] for r in self.store.list_runs()])
        self.assertTrue(self.store.preview_path(self.sha).exists(), 'shared preview cache is kept')
        with self.assertRaises(KeyError):
            self.store.delete_run(drop_id)

    def test_failed_stage_is_recorded(self):
        def broken(*args):
            raise ValueError('模型文件丢失')
        run = self.create(start_s=0.5)
        with self.assertRaises(ValueError):
            run_pipeline.execute(self.store, run['id'], broken)
        run = self.store.read_run(run['id'])
        self.assertEqual((run['status'], run['stage']), ('failed', 'facts'))
        self.assertIn('模型文件丢失', run['error'])
        self.assertEqual(list((self.store.root / 'facts').iterdir()), [])


class RegistryAndConfigTests(unittest.TestCase):
    def test_registry_rejects_duplicates_and_foreign_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            make_video(folder / 'a.avi', seconds=1)
            registry = folder / 'r.json'
            registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
            entry = video_registry.register(folder / 'a.avi', 'cam-x', '测试', path=registry, root=folder, purpose='training')
            self.assertEqual(entry['path'], 'a.avi')
            with self.assertRaisesRegex(ValueError, '已登记'):
                video_registry.register(folder / 'a.avi', 'cam-x', '测试', path=registry, root=folder, purpose='training')
            binding = sop_configs.load('bindings', BINDING_ID, 3)
            with self.assertRaisesRegex(ValueError, '不属于工位绑定'):
                video_registry.source_for(entry['sha256'], binding, registry)

    def test_reference_recording_is_training_lineage(self):
        binding = sop_configs.load('bindings', BINDING_ID, 3)
        entry = video_registry.load_registry()['videos'][0]
        sha = entry['sha256']
        self.assertEqual(video_registry.training_lineage(sha, binding), ['parts', 'penKeypoints', 'wrenchHeads'])
        self.assertEqual(video_registry.source_for(sha, binding), 'station40-camera')
        self.assertEqual(entry['purpose'], 'training', 'every current model was trained on it')
        self.assertIn(sha, video_registry.binding_lineage([binding]))
        self.assertFalse(video_registry.is_acceptance_recording(entry))

    def test_purpose_is_required_and_a_trained_on_recording_never_becomes_a_test_one(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            make_video(folder / 'a.avi', seconds=1)
            make_video(folder / 'b.avi', seconds=2)
            registry = folder / 'r.json'
            registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '用途须是'):
                video_registry.register(folder / 'a.avi', 'cam-x', '测试', path=registry, root=folder)
            sha = video_registry.file_sha256(folder / 'a.avi')
            with self.assertRaisesRegex(ValueError, '不能登记为测试'):
                video_registry.register(folder / 'a.avi', 'cam-x', '张三', path=registry, root=folder, purpose='test',
                                        lineage={sha})
            a = video_registry.register(folder / 'a.avi', 'cam-x', '张三', path=registry, root=folder, purpose='test')
            self.assertTrue(video_registry.is_acceptance_recording(a))
            self.assertFalse(video_registry.is_acceptance_recording(a, {sha}), 'once trained on, no longer acceptance')
            entry = video_registry.set_purpose(sha, 'training', '李四', path=registry)
            self.assertEqual((entry['purpose'], entry['purposeHistory'][-1]['from']), ('training', 'test'))
            with self.assertRaisesRegex(ValueError, '不能改为测试'):
                video_registry.set_purpose(sha, 'test', '李四', lineage={sha}, path=registry)
            with self.assertRaisesRegex(ValueError, '修改人'):
                video_registry.set_purpose(sha, 'tuning', ' ', path=registry)
            self.assertEqual(video_registry.purpose_label(video_registry.find(sha, registry)), '训练')
            self.assertEqual(video_registry.purpose_label({'sha256': 'x'}), '未标用途')
            self.assertEqual(video_registry.purpose_label(None), '未登记')

    def test_published_versions(self):
        catalog = sop_configs.catalog()
        recipes = {r['id']: r['versions'] for r in catalog['recipes']}
        self.assertEqual(recipes['oil-tank'][0], 4, 'v4 is the first published oil-tank recipe')
        self.assertEqual(recipes['oil-tank'], list(range(4, 4 + len(recipes['oil-tank']))), 'versions have no holes')
        self.assertEqual(sop_configs.load('bindings', BINDING_ID)['version'], 3)
        with self.assertRaisesRegex(ValueError, '无效'):
            sop_configs.load('recipes', '../x')


class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        self.tmp = Path(tempfile.mkdtemp())
        make_video(self.tmp / 'clip.avi')
        self.registry = self.tmp / 'registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.sha = video_registry.register(self.tmp / 'clip.avi', 'station40-camera', '测试', path=self.registry, purpose='training')['sha256']
        self.app = create_app(Store(self.tmp / 'platform_data'), registry=self.registry, extractor=FakeExtractor())
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait(self, run_id):
        for _ in range(300):
            run = self.client.get(f'/api/runs/{run_id}').json()['run']
            if run['status'] in ('done', 'failed'):
                return run
            time.sleep(.1)
        self.fail('运行超时')

    def test_page_files_are_revalidated(self):
        # An updated page must never run with a module the browser cached from the previous version.
        for path in ('/', '/app.mjs', '/styles/app.css'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers['cache-control'], 'no-cache', path)

    def test_station_video_import_and_link_support_mkv(self):
        imported = self.client.post('/api/stations/station40/videos/import?filename=second.mkv&by=测试',
                                    content=b'fake-mkv-bytes')
        self.assertEqual(imported.status_code, 200, imported.text)
        entry = imported.json()['video']
        self.assertTrue(entry['path'].endswith('.mkv'))
        self.assertEqual(entry['source'], 'station40-camera')
        self.assertTrue(Path(entry['path']).is_file())
        linked_file = self.tmp / 'third.MKV'
        linked_file.write_bytes(b'third-video')
        linked = self.client.post('/api/stations/station40/videos/link',
                                  json={'path': str(linked_file), 'by': '测试'})
        self.assertEqual(linked.status_code, 200, linked.text)
        linked_entry = linked.json()['video']
        self.assertEqual(Path(linked_entry['path']), linked_file.resolve())
        videos = {v['sha256'] for v in self.client.get('/api/videos').json()}
        self.assertIn(entry['sha256'], videos)
        self.assertIn(linked_entry['sha256'], videos)
        bad = self.client.post('/api/stations/station40/videos/import?filename=notes.txt', content=b'x')
        self.assertEqual(bad.status_code, 400)

    def test_run_replay_and_confirm_over_http(self):
        self.assertIn('oil-tank', {r['id'] for r in self.client.get('/api/configs').json()['recipes']})
        self.assertEqual(self.client.get('/api/videos').json()[0]['sha256'], self.sha)
        bad = self.client.post('/api/runs', json={'recipeId': RECIPE_ID, 'bindingId': BINDING_ID,
                                                  'videoSha256': self.sha, 'start_s': 0, 'end_s': 99})
        self.assertEqual(bad.status_code, 400)
        created = self.client.post('/api/runs', json={'recipeId': RECIPE_ID, 'bindingId': BINDING_ID,
                                                      'videoSha256': self.sha, 'start_s': 0, 'end_s': 3,
                                                      'developmentTrust': ['dip']}).json()
        run = self.wait(created['id'])
        self.assertEqual(run['status'], 'done', run.get('error'))
        detail = self.client.get(f"/api/runs/{created['id']}").json()
        dip = next(o for o in detail['judgment']['observations'] if o['check'] == 'dip')
        image = self.client.get(f"/api/runs/{created['id']}/keyframes/{dip['id']}.jpg")
        self.assertEqual((image.status_code, image.headers['content-type']), (200, 'image/jpeg'))
        part = self.client.get(f"/api/runs/{created['id']}/video", headers={'Range': 'bytes=0-99'})
        self.assertEqual((part.status_code, len(part.content)), (206, 100))
        confirmed = self.client.post(f"/api/runs/{created['id']}/confirmations",
                                     json={'check': 'mark-indicator', 'target': 'indicator', 'start_s': 2,
                                           'end_s': 2.5, 'completed': True, 'by': '张三'}).json()
        self.assertEqual(confirmed['record']['n'], 1)
        revoked = self.client.post(f"/api/runs/{created['id']}/confirmations/1/revoke", json={'by': '张三'})
        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(self.client.get('/api/runs/nope').status_code, 404)
        self.assertEqual(self.client.delete(f"/api/runs/{created['id']}").json(), {'deleted': True, 'id': created['id']})
        self.assertEqual(self.client.get(f"/api/runs/{created['id']}").status_code, 404)
        self.assertNotIn(created['id'], [r['id'] for r in self.client.get('/api/runs').json()])
        self.assertEqual(self.client.delete(f"/api/runs/{created['id']}").status_code, 404)
        self.assertEqual(self.client.post('/api/videos', json={'path': str(self.tmp / 'clip.avi'), 'source': 'x',
                                                                'by': '张三'}).status_code, 400)

    def test_validate_reports_recognition_warnings(self):
        recipe, binding = sop_configs.load('recipes', RECIPE_ID), sop_configs.load('bindings', BINDING_ID)
        result = self.client.post('/api/validate', json={'recipe': recipe, 'binding': binding}).json()
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(result['warnings']), 3)


if __name__ == '__main__':
    unittest.main()
