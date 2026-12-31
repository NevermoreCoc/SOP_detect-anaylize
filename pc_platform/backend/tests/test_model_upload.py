"""上传新训练模型：落库布局、类型识别、去重、名称处理与拒绝规则。

用假权重（zip 魔数 + 任意字节）和注入的 inspector，不加载 ultralytics、不读真实模型目录；
接口层只验证“字节流 → 临时文件 → 模型库”的衔接与参数校验。
"""
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.api import create_app
from app.models import registry, upload
from app.storage import Store

ZIP = b'PK\x03\x04'


def inspector(task='detect', names=('nut', 'cap')):
    return lambda path: {'task': task, 'names': list(names)}


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / 'config'
        (self.configs / 'bindings').mkdir(parents=True)

    def save(self, body=ZIP + b'x' * 32, filename='last.pt', task='detect', **kwargs):
        temp = upload.temp_path(self.root, filename)
        temp.write_bytes(body)
        return upload.save(self.root, temp, filename, inspector=inspector(task), **kwargs)

    def test_stores_training_layout_and_scan_reads_uploaded_kind(self):
        entry = self.save(by='张三', source='工位 40 新采数据')
        self.assertEqual(entry['path'], 'models/last/fit/weights/last.pt')
        self.assertEqual(entry['kind'], 'detector')
        self.assertTrue((self.root / entry['path']).is_file())
        self.assertTrue((self.root / 'models/last/fit/upload.json').is_file())
        models = registry.scan(self.configs, self.root)
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]['kind'], 'detector')
        self.assertTrue(models[0]['training']['uploaded'])
        self.assertEqual(models[0]['training']['classes'], ['nut', 'cap'])
        self.assertEqual(models[0]['training']['by'], '张三')

    def test_manual_copies_in_models_are_scanned_with_file_flags(self):
        """手动拷进 PC 模型库的文件也要出卡片：pt/onnx 各自是否存在，只有 onnx 也列出来但标缺 .pt。"""
        manual = self.root / 'models' / 'copied'
        manual.mkdir(parents=True)
        (manual / 'copied.pt').write_bytes(ZIP + b'pt')
        (manual / 'copied.onnx').write_bytes(b'onnx-bytes')
        only_onnx = self.root / 'models' / 'only'
        only_onnx.mkdir(parents=True)
        (only_onnx / 'only.onnx').write_bytes(b'only-onnx')
        (self.root / 'models' / 'loose.pt').write_bytes(ZIP + b'loose')
        models = {m['name']: m for m in registry.scan(self.configs, self.root)}
        copied = models['copied']
        self.assertEqual(copied['path'], 'models/copied/copied.pt')
        self.assertEqual((copied['exists'], copied['files']), (True, {'pt': True, 'onnx': True}))
        self.assertEqual(copied['onnxPath'], 'models/copied/copied.onnx')
        self.assertEqual(copied['onnxSha256'], hashlib.sha256(b'onnx-bytes').hexdigest())
        only = models['only']
        self.assertEqual((only['path'], only['exists']), ('models/only/only.onnx', False))
        self.assertEqual(only['files'], {'pt': False, 'onnx': True})
        self.assertIsNone(only['kind'])
        self.assertEqual(models['loose']['path'], 'models/loose.pt')
        self.assertEqual(models['loose']['kind'], None, '没有训练信息的拷贝文件类型待 Orin 转换后补')

    def test_pose_weights_scan_as_keypoints(self):
        entry = self.save(task='pose')
        self.assertEqual(entry['kind'], 'keypoints')
        self.assertEqual(registry.scan(self.configs, self.root)[0]['kind'], 'keypoints')

    def test_same_weights_are_reused_not_duplicated(self):
        first = self.save()
        second = self.save()
        self.assertTrue(second.get('duplicate'))
        self.assertEqual(second['path'], first['path'])
        self.assertEqual(len(registry.scan(self.configs, self.root)), 1)

    def test_same_name_with_different_weights_gets_a_new_folder(self):
        first = self.save()
        second = self.save(body=ZIP + b'y' * 32)
        self.assertNotEqual(second['path'], first['path'])
        self.assertEqual(second['name'], 'last-2')
        self.assertEqual(len(registry.scan(self.configs, self.root)), 2)

    def test_rejects_empty_non_pt_unknown_task_and_oversize(self):
        with self.assertRaises(ValueError):
            self.save(body=b'')
        with self.assertRaises(ValueError):
            self.save(body=b'not a zip at all')
        with self.assertRaises(ValueError):
            self.save(task='segment')
        temp = upload.temp_path(self.root, 'big.pt')
        temp.write_bytes(ZIP + b'x' * 40)
        with self.assertRaises(ValueError):
            upload.save(self.root, temp, 'big.pt', inspector=inspector(), max_bytes=10)
        self.assertFalse(temp.exists())      # 临时文件不留在 .incoming/

    def test_clean_name_drops_paths_and_illegal_characters(self):
        self.assertEqual(upload.clean_name('C:\\tmp\\油箱 组件.pt'), '油箱 组件')
        self.assertEqual(upload.clean_name('a/b:c*?.pt'), 'b-c')
        self.assertEqual(upload.clean_name(''), 'model')

    def test_rename_moves_the_model_folder_and_cleans_the_name(self):
        self.save()
        result = upload.rename(self.root, 'models/last/fit/weights/last.pt', ' 油箱:检测 ')
        self.assertEqual((result['oldName'], result['name']), ('last', '油箱-检测'))
        self.assertTrue((self.root / result['path']).is_file())
        self.assertFalse((self.root / 'models/last').exists(), '旧目录整个移走')
        meta = json.loads((self.root / 'models/油箱-检测/fit/upload.json').read_text(encoding='utf-8'))
        self.assertEqual(meta['name'], '油箱-检测')

    def test_rename_refuses_a_name_already_taken_and_paths_outside_the_library(self):
        self.save(filename='a.pt')
        self.save(body=ZIP + b'y' * 32, filename='b.pt')
        with self.assertRaisesRegex(ValueError, '已有名为'):
            upload.rename(self.root, 'models/a/fit/weights/last.pt', 'b')
        with self.assertRaisesRegex(ValueError, '只能改 PC 模型库'):
            upload.rename(self.root, 'outputs/a/fit/weights/last.pt', 'c')
        with self.assertRaisesRegex(ValueError, '请填写新的模型名'):
            upload.rename(self.root, 'models/a/fit/weights/last.pt', '  ')
        self.assertTrue((self.root / 'models/a/fit/weights/last.pt').is_file(), '拒绝时不改名')


class UploadApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / 'config'
        (self.configs / 'bindings').mkdir(parents=True)
        app = create_app(store=Store(self.root / 'store'), configs=self.configs, model_root=self.root,
                         start_worker=False)
        self.client = TestClient(app)

    def upload_named(self):
        """上传一份带名称与介绍、不填上传人的权重；返回接口的回执。"""
        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}):
            response = self.client.post('/api/models/upload',
                                        params={'filename': 'last.pt', 'name': '油箱检测', 'note': '夜班现场数据'},
                                        content=ZIP + b'n' * 48, headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_upload_endpoint_stores_weights_and_reports_kind(self):
        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}):
            response = self.client.post('/api/models/upload?filename=nut.pt&by=%E5%BC%A0%E4%B8%89',
                                        content=ZIP + b'z' * 64,
                                        headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data['kind'], 'detector')
        self.assertEqual(data['name'], 'nut')
        self.assertTrue((self.root / data['path']).is_file())

    def test_upload_endpoint_rejects_unknown_extensions(self):
        response = self.client.post('/api/models/upload?filename=nut.txt&by=x', content=ZIP + b'z' * 8)
        self.assertEqual(response.status_code, 400)

    def test_upload_accepts_onnx_alone_and_attaches_to_same_name_model(self):
        """同一个上传口也收 .onnx：没有同名 .pt 就建只有 ONNX 的卡片，有同名模型就补到它旁边。"""
        response = self.client.post('/api/models/upload?filename=nut.onnx&by=x', content=b'onnx-only',
                                    headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual((data['path'], data['attached'], data['files']),
                         ('models/nut/fit/weights/last.onnx', False, {'pt': False, 'onnx': True}))
        self.assertTrue((self.root / data['path']).is_file())
        # 之后上传同名 .pt 会复用这个目录，pt 与 onnx 配成同一张卡片。
        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}):
            pt = self.client.post('/api/models/upload?filename=nut.pt&by=x', content=ZIP + b'p' * 40,
                                  headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(pt.status_code, 200, pt.text)
        self.assertEqual(pt.json()['path'], 'models/nut/fit/weights/last.pt')
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == pt.json()['path'])
        self.assertEqual(listed['files'], {'pt': True, 'onnx': True})
        # 已有同名 .pt 时再传 .onnx：补到权重旁边，不新建模型。
        attached = self.client.post('/api/models/upload?filename=nut.onnx&by=x', content=b'onnx-2',
                                    headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(attached.status_code, 200, attached.text)
        self.assertEqual((attached.json()['path'], attached.json()['attached']),
                         ('models/nut/fit/weights/last.pt', True))
        self.assertEqual((self.root / 'models/nut/fit/weights/last.onnx').read_bytes(), b'onnx-2')

    def test_upload_sends_to_multiple_target_orins(self):
        """目标支持多台 Orin：一次上传送到每个目标，回执里逐台给出结果。"""
        calls = []

        def fake_post(url, *, token=None, payload=None, body=None, content_type=None, timeout=10):
            calls.append(url)
            return {'model': {'sha256': payload['sha256'], 'state': 'queued', 'filename': 'nut.pt'}}

        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}), \
                mock.patch('app.models.dispatch.post', side_effect=fake_post):
            response = self.client.post(
                '/api/models/upload?filename=nut.pt&by=%E5%BC%A0%E4%B8%89'
                '&edge=http://10.0.0.20:8780&edge=http://10.0.0.21:8780&edge=http://10.0.0.20:8780',
                content=ZIP + b'm' * 64, headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual([item['edge'] for item in data['dispatches']],
                         ['http://10.0.0.20:8780', 'http://10.0.0.21:8780'])
        self.assertEqual(len(calls), 2, '重复目标只送一次')
        self.assertIsNone(data['dispatch'], '多目标时用 dispatches 列表')

    def test_upload_accepts_a_name_and_a_note_without_an_uploader(self):
        """上传时可命名、写介绍；上传人不是必填，缺省也能入库。"""
        data = self.upload_named()
        self.assertEqual((data['name'], data['note']), ('油箱检测', '夜班现场数据'))
        self.assertEqual(data['path'], 'models/油箱检测/fit/weights/last.pt')
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == data['path'])
        self.assertEqual((listed['name'], listed['note'], listed['noteBy']), ('油箱检测', '夜班现场数据', ''))

    def test_an_optional_onnx_is_stored_next_to_the_weights_and_sent_along(self):
        """选填的 ONNX 存在权重旁边（同名不同后缀），送达 Orin 时一起带过去。"""
        data = self.upload_named()
        response = self.client.post('/api/models/onnx', params={'weights': data['path']}, content=b'onnx bytes',
                                    headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['onnx'], 'models/油箱检测/fit/weights/last.onnx')
        self.assertEqual((self.root / response.json()['onnx']).read_bytes(), b'onnx bytes')
        calls = []

        def fake_post(url, *, token=None, payload=None, body=None, content_type=None, timeout=10):
            calls.append(payload)
            return {'model': {'sha256': payload['sha256'], 'state': 'queued', 'filename': 'last.pt'}}

        with mock.patch('app.models.dispatch.post', side_effect=fake_post):
            response = self.client.post('/api/models/dispatch',
                                        json={'weights': data['path'], 'edge': 'http://10.0.0.20:8780', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(base64.b64decode(calls[0]['onnxBase64']), b'onnx bytes', 'ONNX 与权重一起送到边缘端')
        bad = self.client.post('/api/models/onnx', params={'weights': 'models/nope/fit/weights/last.pt'}, content=b'x')
        self.assertEqual(bad.status_code, 400)

    def test_rename_moves_the_model_over_http(self):
        self.upload_named()
        response = self.client.post('/api/models/rename',
                                    json={'weights': 'models/油箱检测/fit/weights/last.pt', 'name': '油箱检测 v2', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['path'], 'models/油箱检测 v2/fit/weights/last.pt')
        names = [m['name'] for m in self.client.get('/api/models').json()['models']]
        self.assertEqual(names, ['油箱检测 v2'])

    def test_rename_is_refused_while_objects_use_the_model_and_on_a_taken_name(self):
        self.upload_named()
        weights = 'models/油箱检测/fit/weights/last.pt'
        path = self.configs / 'bindings' / 'demo' / 'v1.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'id': 'demo', 'version': 1, 'objects': {'wrench': {'model': 'nut'}},
                                    'models': {'nut': {'kind': 'detector', 'weights': weights}}}), encoding='utf-8')
        response = self.client.post('/api/models/rename', json={'weights': weights, 'name': '别的名字'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('解除占用', response.json()['error'])
        path.write_text(json.dumps({'id': 'demo', 'version': 1, 'objects': {}, 'models': {}}), encoding='utf-8')
        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['cap']}):
            response = self.client.post('/api/models/upload?filename=cap.pt', content=ZIP + b'c' * 48,
                                        headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.post('/api/models/rename', json={'weights': weights, 'name': 'cap'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('已有名为 cap', response.json()['error'])
        self.assertTrue((self.root / weights).is_file(), '拒绝时不改名')

    def test_upload_with_a_target_orin_sends_the_weights_for_conversion(self):
        """上传时选目标 Orin：权重同时送到它的模型库，回执里带上转换任务；上传本身不绑定工位。"""
        calls = []

        def fake_post(url, *, token=None, payload=None, body=None, content_type=None, timeout=10):
            calls.append({'url': url, 'payload': payload})
            return {'model': {'sha256': payload['sha256'], 'state': 'queued', 'filename': 'nut.pt',
                              'task': 'detect', 'kind': 'detector', 'imgsz': 640, 'engines': []}}

        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}), \
                mock.patch('app.models.dispatch.post', side_effect=fake_post):
            response = self.client.post(
                '/api/models/upload?filename=nut.pt&by=%E5%BC%A0%E4%B8%89&edge=http://10.0.0.20:8780',
                content=ZIP + b'w' * 64, headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(calls[0]['url'], 'http://10.0.0.20:8780/api/edge/models')
        self.assertEqual(calls[0]['payload']['task'], 'detect')
        self.assertEqual(data['dispatch']['edge'], 'http://10.0.0.20:8780')
        self.assertEqual(data['dispatch']['model']['state'], 'queued')

    def test_upload_keeps_the_weights_when_the_orin_is_unreachable(self):
        """Orin 连不上时上传仍然成功：权重已在 PC 模型库，原因写在 dispatch.error 里。"""
        with mock.patch('app.models.upload.inspect', return_value={'task': 'detect', 'names': ['nut']}), \
                mock.patch('app.models.dispatch.post', side_effect=ValueError('连不上 Orin http://10.0.0.20:8780')):
            response = self.client.post(
                '/api/models/upload?filename=nut.pt&by=%E5%BC%A0%E4%B8%89&edge=http://10.0.0.20:8780',
                content=ZIP + b'v' * 64, headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue((self.root / data['path']).is_file())
        self.assertIn('连不上 Orin', data['dispatch']['error'])


if __name__ == '__main__':
    unittest.main()
