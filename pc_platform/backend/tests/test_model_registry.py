"""Model registry: what training left behind, where each model is used, swapping a binding's model, trial runs."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from app.models import dispatch, registry as reg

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
        self.parts = training(self.root, 'models/parts_v1', 'detect', 'data/ds/data.yaml', RESULTS, b'A')
        self.kp = training(self.root, 'models/kp_v1', 'pose', str(self.root / 'data/kp/data.yaml'), POSE, b'K')
        self.new = training(self.root, 'models/20261109-100000-ab12', 'detect', 'data/ds/data.yaml', RESULTS, b'N', imgsz=960)
        self.old = training(self.root, 'models/old_trial', 'detect', 'gone/data.yaml', RESULTS, b'O')
        self.configs = self.root / 'configs'
        write(self.configs / 'bindings/b/v1.json', json.dumps(binding(1, self.old, self.kp, b'O')))
        write(self.configs / 'bindings/b/v2.json', json.dumps(binding(2, self.parts, self.kp)))
        self.binding = binding(2, self.parts, self.kp)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def entry(self, path):
        return next(m for m in reg.scan(self.configs, self.root) if m['path'] == path)


class ScanTests(Fixture):
    def test_scan_reads_the_model_library_and_where_each_model_is_used(self):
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
        self.assertEqual((new['name'], new['usedBy']), ('20261109-100000-ab12', []))
        old = self.entry(self.old)
        self.assertEqual(old['usedBy'], [{'binding': 'b', 'version': 1, 'slot': 'parts', 'latest': False}])
        self.assertTrue(old['training']['datasetMissing'])
        self.assertNotIn('hands', [m['name'] for m in models], 'models without weights files are not listed')
        self.assertEqual([m['path'] for m in models if not m['path'].startswith('models/')], [],
                         '训练产物（outputs/）不出现在模型管理里')

    def test_external_layout_with_args_at_the_run_root_is_recognized(self):
        """外部训练/合并的模型常把 args.yaml 放在 <run>/；权重在 fit/weights/ 下也要认类型。"""
        write(self.root / 'models/merged/args.yaml', 'task: detect\ndata: gone/data.yaml\nepochs: 10\nimgsz: 640\n')
        write(self.root / 'models/merged/fit/weights/last.pt', b'M')
        entry = self.entry('models/merged/fit/weights/last.pt')
        self.assertEqual(entry['kind'], 'detector')
        self.assertEqual(entry['training']['epochs'], 10)
        self.assertTrue(entry['training']['datasetMissing'])

    def test_metrics_judge_pose_models_by_the_pose_map(self):
        self.assertEqual(self.entry(self.kp)['training']['metrics']['best']['epoch'], 2)
        self.assertEqual(self.entry(self.kp)['training']['metrics']['key'], 'mAP50-95(P)')
        self.assertIsNone(reg.metrics(self.root / 'missing.csv'))

    def test_sha256_is_remembered_until_the_file_changes(self):
        path = self.root / self.new
        first = reg.file_sha256(path)
        write(path, b'changed!')
        self.assertNotEqual(reg.file_sha256(path), first)


class ObjectSlotTests(Fixture):
    """对象选用模型时生成模型位置：同一份权重复用，新的按模型名建位置。"""

    def slot(self, path, names, slot=None):
        return reg.object_slot(self.binding, self.entry(path), names, slot, '张三')

    def test_a_new_model_gets_a_slot_named_after_it(self):
        name, spec, warnings = self.slot(self.new, ['wrench', 'pen', 'can'])
        self.assertEqual((name, spec['kind'], spec['weights']), ('model_20261109-100000-ab12', 'detector', self.new))
        self.assertEqual(spec['factsFile'], 'model_20261109-100000-ab12.jsonl')
        self.assertEqual(spec['predict']['imgsz'], 960, '新位置按训练尺寸运行')
        self.assertEqual(spec['trainedOnVideos'], [], '模型库来的权重不强制登记训练录像')
        self.assertTrue(spec['registered']['added'])
        self.assertIn('3 个类别', ' '.join(warnings))
        self.assertNotIn('model_20261109-100000-ab12', self.binding['models'], '只返回位置内容，绑定本身不改')

    def test_the_same_weights_reuse_the_existing_slot(self):
        """同一份权重被别的对象再选一次时沿用已有位置，不重复登记。"""
        name, spec, warnings = self.slot(self.parts, ['wrench'])
        self.assertEqual(name, 'parts')
        self.assertEqual(spec['weights'], self.parts)
        self.assertIn('沿用已有的模型位置 parts', ' '.join(warnings))

    def test_keypoint_models_also_get_a_slot(self):
        path = training(self.root, 'models/kp2', 'pose', str(self.root / 'data/kp/data.yaml'), POSE, b'K2')
        name, spec, _ = reg.object_slot(self.binding, self.entry(path), ['tip_visible', 'tip_hidden'])
        self.assertEqual((name, spec['kind'], spec['predict']), ('kp2', 'keypoints', {'conf': 0.25}))

    def test_bad_names_and_non_weight_models_are_refused(self):
        for bad in ('parts', '2nd', 'a' * 33):
            with self.assertRaises(ValueError):
                self.slot(self.new, ['wrench'], bad)
        _name, _spec, warnings = self.slot(self.new, [])
        self.assertEqual(warnings, [], '没有类别表时不编造提示')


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
        from app.storage import Store
        from app.api import create_app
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
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == self.new)
        self.assertEqual((listed['conversions'], listed['converted']), ({}, []), '转换状态来自平台记录，不访问 Orin')
        self.assertEqual(self.client.get('/api/models/classes', params={'path': 'x.pt'}).status_code, 400)
        response = self.client.post('/api/models/slot', json={'binding': self.binding, 'weights': self.new, 'by': '张三'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('送到边缘端', response.json()['error'], '没在 Orin 上转好的模型不能配给对象')
        for path in (self.new, self.parts):
            dispatch.record(reg.file_sha256(self.root / path), self.root / 'platform_data', path=path,
                            url='http://orin:8780', model={'state': 'done'})
        response = self.client.post('/api/models/slot', json={'binding': self.binding, 'weights': self.new, 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual((result['slot'], result['spec']['weights'], result['names']),
                         ('model_20261109-100000-ab12', self.new, ['wrench', 'pen', 'can']))
        response = self.client.post('/api/models/slot', json={'binding': self.binding, 'weights': self.parts})
        self.assertEqual((response.json()['slot'], response.json()['spec']['weights']), ('parts', self.parts),
                         '同一份权重沿用已有位置')
        response = self.client.post('/api/models/slot', json={'binding': self.binding, 'weights': self.new,
                                                              'slot': 'detector2', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()['slot'], response.json()['spec']['factsFile']), ('detector2', 'detector2.jsonl'))
        self.assertFalse((self.configs / 'bindings/b/v3.json').exists(), '选模型只返回位置内容；发布是另一回事')


if __name__ == '__main__':
    unittest.main()
