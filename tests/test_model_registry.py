"""Model registry: what training left behind, where each model is used, swapping a binding's model, trial runs."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from prototype_sop import model_registry as reg

RESULTS = ('epoch,time,train/box_loss,metrics/precision(B),metrics/recall(B),metrics/mAP50(B),metrics/mAP50-95(B)\n'
           '1,1,2.0,0.1,0.2,0.3,0.10\n2,2,1.5,0.5,0.6,0.7,0.40\n3,3,1.2,0.4,0.5,0.6,0.35\n')
POSE = ('epoch,metrics/mAP50-95(B),metrics/mAP50-95(P)\n1,0.9,0.2\n2,0.1,0.8\n')


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('utf-8') if isinstance(text, str) else text)


def training(root, run, task, data, results, weights=b'w', imgsz=640):
    write(root / f'{run}/fit/args.yaml', f'task: {task}\ndata: {data}\nepochs: 3\nimgsz: {imgsz}\n')
    write(root / f'{run}/fit/results.csv', results)
    write(root / f'{run}/fit/weights/last.pt', weights)
    return f'{run}/fit/weights/last.pt'


def binding(version, parts, kp, sha=b'A'):
    return {'schemaVersion': 'sop.binding.v2', 'id': 'b', 'version': version, 'recipeId': 'r',
            'models': {'parts': {'kind': 'detector', 'weights': parts, 'sha256': reg.video_registry.hashlib.sha256(sha).hexdigest(),
                                 'predict': {'imgsz': 640}, 'trainedOnVideos': ['v1'], 'factsFile': 'detections.jsonl'},
                       'kp': {'kind': 'keypoints', 'weights': kp, 'factsFile': 'kp.jsonl'},
                       'hands': {'kind': 'hands', 'implementation': 'mediapipe', 'factsFile': 'hands.jsonl'}},
            'objects': {'wrench': {'model': 'parts', 'classes': ['wrench']}, 'pen': {'model': 'parts', 'classes': ['pen'], 'keypoints': 'kp'}}}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        write(self.root / 'data/ds/data.yaml', 'train: images/train\nval: images/val\nnames:\n  0: wrench\n  1: pen\n  2: can\n')
        write(self.root / 'data/ds/manifest.json', json.dumps({'role_note': '同一录像的另一时间段'}))
        write(self.root / 'data/kp/data.yaml', 'train: images/train\nval: images/train\nkpt_shape: [2, 3]\nnames:\n  0: tip_visible\n  1: tip_hidden\n')
        self.parts = training(self.root, 'outputs/parts_v1', 'detect', 'data/ds/data.yaml', RESULTS, b'A')
        self.kp = training(self.root, 'outputs/kp_v1', 'pose', str(self.root / 'data/kp/data.yaml'), POSE, b'K')
        self.new = training(self.root, 'outputs/jobs/20261109-100000-ab12', 'detect', 'data/ds/data.yaml', RESULTS, b'N', imgsz=960)
        self.old = training(self.root, 'outputs/old_trial', 'detect', 'gone/data.yaml', RESULTS, b'O')
        self.configs = self.root / 'configs'
        write(self.configs / 'bindings/b/v1.json', json.dumps(binding(1, self.old, self.kp, b'O')))
        write(self.configs / 'bindings/b/v2.json', json.dumps(binding(2, self.parts, self.kp)))
        self.binding = binding(2, self.parts, self.kp)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def entry(self, path):
        return next(m for m in reg.scan(self.configs, self.root) if m['path'] == path)


class ScanTests(Fixture):
    def test_scan_reads_training_outputs_and_where_each_model_is_used(self):
        models = reg.scan(self.configs, self.root)
        self.assertEqual([m['path'] for m in models[:2]], [self.parts, self.kp], 'models in use by a latest binding come first')
        parts = models[0]
        self.assertEqual(parts['kind'], 'detector')
        self.assertEqual(parts['usedBy'], [{'binding': 'b', 'version': 2, 'slot': 'parts', 'latest': True}])
        self.assertEqual(parts['training']['classes'], ['wrench', 'pen', 'can'])
        self.assertEqual((parts['training']['validation'], parts['training']['validationNote']), ('holdout', '同一录像的另一时间段'))
        self.assertEqual(parts['training']['metrics']['best'], {'epoch': 2, 'precision(B)': 0.5, 'recall(B)': 0.6, 'mAP50(B)': 0.7, 'mAP50-95(B)': 0.4})
        self.assertEqual(parts['training']['metrics']['epochs'], 3)
        kp = models[1]
        self.assertEqual((kp['kind'], kp['training']['validation'], kp['training']['keypoints']), ('keypoints', 'replay', [2, 3]),
                         'an absolute data path written by training is still found')
        new = self.entry(self.new)
        self.assertEqual((new['name'], new['job'], new['usedBy']), ('任务 20261109-100000-ab12', '20261109-100000-ab12', []))
        old = self.entry(self.old)
        self.assertEqual(old['usedBy'], [{'binding': 'b', 'version': 1, 'slot': 'parts', 'latest': False}])
        self.assertTrue(old['training']['datasetMissing'])
        self.assertNotIn('hands', [m['name'] for m in models], 'models without weights files are not listed')

    def test_metrics_judge_pose_models_by_the_pose_map(self):
        self.assertEqual(self.entry(self.kp)['training']['metrics']['best']['epoch'], 2)
        self.assertEqual(self.entry(self.kp)['training']['metrics']['key'], 'mAP50-95(P)')
        self.assertIsNone(reg.metrics(self.root / 'missing.csv'))

    def test_sha256_is_remembered_until_the_file_changes(self):
        path = self.root / self.new
        first = reg.file_sha256(path)
        write(path, b'changed!')
        self.assertNotEqual(reg.file_sha256(path), first)


class RegistrationTests(Fixture):
    def register(self, slot, path, names, old_names=None, trained=('v1',)):
        return reg.registration(self.binding, slot, self.entry(path), names, old_names, list(trained), ['v1', 'v2'], '张三')

    def test_a_detector_with_the_bound_classes_takes_the_slot(self):
        spec, warnings = self.register('parts', self.new, ['wrench', 'pen', 'can'], trained=['v1', 'v2', 'v1'])
        self.assertEqual((spec['weights'], spec['sha256']), (self.new, self.entry(self.new)['sha256']))
        self.assertEqual(spec['trainedOnVideos'], ['v1', 'v2'])
        self.assertEqual(spec['factsFile'], 'detections.jsonl', 'everything else of the slot stays')
        self.assertEqual(spec['predict'], {'imgsz': 640})
        self.assertEqual(spec['registered']['replaced'], self.parts)
        self.assertIn('data/ds/data.yaml', spec['trainedOnNote'])
        text = ' '.join(warnings)
        self.assertIn('验收记录', text)
        self.assertIn('960', text, 'trained at another input size than the slot runs')
        self.assertIn('1 个类别未被任何对象使用', text)

    def test_what_does_not_fit_is_refused(self):
        with self.assertRaisesRegex(ValueError, '没有工位绑定在用的类别：pen'):
            self.register('parts', self.new, ['wrench'])
        with self.assertRaisesRegex(ValueError, '需要关键点模型'):
            self.register('kp', self.new, ['wrench', 'pen'])
        with self.assertRaisesRegex(ValueError, '现在用的就是'):
            self.register('parts', self.parts, ['wrench', 'pen'])
        with self.assertRaisesRegex(ValueError, '关键点模型的类别须与现在的一致'):
            self.binding['models']['kp']['weights'] = self.old
            reg.registration(self.binding, 'kp', {**self.entry(self.kp), 'sha256': 'x'}, ['a', 'b'], ['tip_visible', 'tip_hidden'], ['v1'], ['v1'])
        with self.assertRaisesRegex(ValueError, '训练画面来自哪些录像'):
            self.register('parts', self.new, ['wrench', 'pen'], trained=[])
        with self.assertRaisesRegex(ValueError, '已登记'):
            self.register('parts', self.new, ['wrench', 'pen'], trained=['v9'])
        with self.assertRaisesRegex(ValueError, '测试录像不能作为训练来源'):
            reg.registration(self.binding, 'parts', self.entry(self.new), ['wrench', 'pen'], None, ['v2'],
                             {'v1': 'training', 'v2': 'test'})
        with self.assertRaisesRegex(ValueError, '不是用权重文件'):
            self.register('hands', self.new, [])
        with self.assertRaisesRegex(ValueError, '没有模型位置'):
            self.register('nope', self.new, [])


class FakeBoxes:
    def __init__(self, rows):
        self.cls = [r[0] for r in rows]
        self.conf = [r[1] for r in rows]
        self.xyxyn = [r[2] for r in rows]

    def __len__(self):
        return len(self.cls)


class FakeModel:
    names = {0: 'wrench', 1: 'pen', 2: 'can'}

    def __init__(self):
        self.calls = []

    def predict(self, frame, **options):
        self.calls.append(options)
        result = type('R', (), {})()
        result.names, result.keypoints = self.names, None
        result.boxes = FakeBoxes([(1, 0.4, [0.1, 0.2, 0.3, 0.4]), (0, 0.9, [0.5, 0.5, 0.6, 0.6])])
        return [result]


class ServerTests(Fixture):
    def setUp(self):
        super().setUp()
        import cv2
        import numpy as np
        from fastapi.testclient import TestClient
        from prototype_sop.platform_store import Store
        from prototype_sop.server import create_app
        video = self.root / 'clip.avi'
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (64, 48))
        for k in range(20):
            writer.write(np.full((48, 64, 3), k * 10, np.uint8))
        writer.release()
        registry = self.root / 'registry.json'
        write(registry, json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': [
            {'sha256': 'v1', 'path': 'clip.avi', 'source': 'cam'}]}))
        self.model = FakeModel()
        self.loaded = []
        models = reg.Models(loader=lambda p: self.loaded.append(Path(p).as_posix()) or self.model)
        app = create_app(Store(self.root / 'platform_data'), registry=registry, configs=self.configs, start_worker=False,
                         models=models, model_root=self.root)
        self.client = TestClient(app)

    def test_list_trial_and_registration(self):
        data = self.client.get('/api/models').json()
        self.assertEqual(data['videos'], [{'sha256': 'v1', 'name': 'clip.avi', 'source': 'cam'}])
        self.assertIn(self.new, [m['path'] for m in data['models']])

        response = self.client.post('/api/models/trial', json={'weights': [self.parts, self.new], 'video': 'v1', 't': 1.0, 'conf': 0.3})
        self.assertEqual(response.status_code, 200, response.text)
        trial = response.json()
        self.assertEqual((trial['width'], trial['height'], trial['duration']), (64, 48, 2.0))
        self.assertTrue(trial['frame'].startswith('data:image/jpeg;base64,'))
        self.assertEqual([r['path'] for r in trial['results']], [self.parts, self.new])
        self.assertEqual([d['name'] for d in trial['results'][0]['detections']], ['wrench', 'pen'], 'most confident first')
        self.assertEqual(len(self.model.calls), 4, 'each newly loaded model is warmed up once, not timed')
        self.assertEqual(self.model.calls[-1]['imgsz'], 960, 'each model runs at the size it was trained at')
        self.assertEqual(self.model.calls[0]['conf'], 0.3)

        for body, message in (({'weights': [], 'video': 'v1'}, '一到两个'), ({'weights': ['x.pt'], 'video': 'v1'}, '不在模型列表'),
                              ({'weights': [self.new], 'video': 'v9'}, '已登记的录像'),
                              ({'weights': [self.new], 'video': 'v1', 'conf': 2}, '置信度')):
            response = self.client.post('/api/models/trial', json=body)
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, response.json()['error'])

        self.assertEqual(self.client.get('/api/models/classes', params={'path': self.new}).json(), ['wrench', 'pen', 'can'])
        self.assertEqual(self.client.get('/api/models/classes', params={'path': 'x.pt'}).status_code, 400)
        response = self.client.post('/api/models/registration', json={
            'binding': self.binding, 'slot': 'parts', 'weights': self.new, 'trainedOnVideos': ['v1'], 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual((result['slot'], result['spec']['weights'], result['names']), ('parts', self.new, ['wrench', 'pen', 'can']))
        response = self.client.post('/api/models/registration', json={'binding': self.binding, 'slot': 'parts', 'weights': self.new})
        self.assertIn('训练画面', response.json()['error'])
        self.assertFalse((self.configs / 'bindings/b/v3.json').exists(), 'registration only returns the slot; publishing is separate')


if __name__ == '__main__':
    unittest.main()
