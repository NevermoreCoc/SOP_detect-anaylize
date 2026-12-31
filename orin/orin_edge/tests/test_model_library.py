"""独立模型库：接收 PC 上传的 .pt、按指纹存盘、导出 engine，并供工位绑定按指纹复用。

权重与 engine 都是合成的假字节，导出器也是假的，所以这里验证的是校验、落盘、状态与复用规则，
不是 TensorRT 导出结果。边界：不连 PC、不跑真实推理。
"""
import base64
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from edge.station import deploy, model_library


def fake_exporter(entry, root=None, half=True):
    """假导出器：只写一个占位 engine，避免测试里真的跑 TensorRT。"""
    target = Path(root) / entry['engine']
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b'engine ' + entry['model'].encode())
    return {**entry, 'half': half, 'engineSha256': '0' * 64}


class ModelLibraryTest(unittest.TestCase):
    """模型库的校验、转换状态与 engine 复用；权重与 engine 都是合成内容。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / 'repo'
        self.payload = b'fake weights of a library model'
        self.sha = hashlib.sha256(self.payload).hexdigest()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def data(self, sha=None, filename='nut.pt', payload=None, **extra):
        """拼一条上传请求体；默认用 setUp 里生成的合成权重与其指纹。"""
        body = payload if payload is not None else self.payload
        return {'sha256': sha or self.sha, 'filename': filename, 'task': 'detect',
                'contentBase64': base64.b64encode(body).decode(), 'by': '张工', **extra}

    def test_receive_rejects_bad_input(self):
        """缺操作人、指纹格式不对、不是 .pt、坏 base64 或内容与指纹不符都拒收，且不落盘。"""
        with self.assertRaises(ValueError):
            model_library.receive({**self.data(), 'by': ''}, root=self.root)
        with self.assertRaises(ValueError):
            model_library.receive(self.data(sha='abc'), root=self.root)
        with self.assertRaises(ValueError):
            model_library.receive(self.data(filename='nut.onnx'), root=self.root)
        with self.assertRaises(ValueError):
            model_library.receive({**self.data(), 'contentBase64': '***'}, root=self.root)
        with self.assertRaises(ValueError):
            model_library.receive(self.data(payload=b'other weights'), root=self.root)
        self.assertFalse((self.root / 'models' / 'library').exists())

    def test_convert_writes_engine_next_to_the_weights(self):
        """上传后在本机导出 engine：pt/onnx/engine 同目录同基名，记录变 done、状态接口能查到。"""
        info = model_library.receive(self.data(), root=self.root, exporter=fake_exporter, wait=True)
        self.assertEqual(info['state'], 'done', info.get('error'))
        self.assertEqual((info['task'], info['kind']), ('detect', 'detector'))
        self.assertEqual(info['path'], f'models/library/{self.sha}/nut/nut.pt', '权重按 指纹/模型名称/模型名称.pt 存')
        self.assertEqual((self.root / info['path']).read_bytes(), self.payload)
        engine = self.root / 'models/library' / self.sha / 'nut' / 'nut.engine'
        self.assertEqual(engine.read_bytes(), b'engine ' + self.sha[:12].encode(), 'engine 与权重同目录同基名')
        manifest = json.loads((self.root / 'models/library' / self.sha / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['engines'][0]['imgsz'], 640)
        self.assertEqual(manifest['engines'][0]['engine'], f'models/library/{self.sha}/nut/nut.engine')
        self.assertEqual([m['sha256'] for m in model_library.status(self.root)], [self.sha])
        self.assertEqual(model_library.load(self.sha, self.root)['filename'], 'nut.pt')
        self.assertEqual(model_library.engine_for(self.sha, 640, self.root), engine)

    def test_the_model_name_becomes_the_folder_and_is_cleaned(self):
        """模型名称（PC 上传时填的显示名）作为目录名与基名：非法字符替换成“-”，没给时用文件名。"""
        info = model_library.receive(self.data(name='油箱:检测'), root=self.root, exporter=fake_exporter, wait=True)
        self.assertEqual(info['name'], '油箱-检测')
        self.assertEqual(info['path'], f'models/library/{self.sha}/油箱-检测/油箱-检测.pt')
        again = model_library.receive(self.data(name='油箱:检测'), root=self.root, exporter=fake_exporter, wait=True)
        self.assertEqual(again['path'], info['path'], '同一指纹不重复落盘')

    def test_an_optional_onnx_is_kept_next_to_the_weights(self):
        """选传的 onnx 与 .pt 同目录同基名；转换状态只由 .pt 的 engine 决定。"""
        info = model_library.receive(self.data(onnxBase64=base64.b64encode(b'onnx payload').decode()),
                                     root=self.root, exporter=fake_exporter, wait=True)
        path = self.root / 'models/library' / self.sha / 'nut' / 'nut.onnx'
        self.assertEqual(path.read_bytes(), b'onnx payload')
        self.assertEqual(info['onnx'], f'models/library/{self.sha}/nut/nut.onnx')

    def test_orphaned_running_conversion_is_marked_failed_on_status(self):
        """Orin 重启后没有线程在跑的 running/queued 记录不能永远显示转换中：查到即改为失败。"""
        model_library.receive(self.data(), root=self.root, exporter=fake_exporter, wait=True)
        manifest = model_library.manifest_path(self.sha, self.root)
        saved = json.loads(manifest.read_text(encoding='utf-8'))
        saved.update(state='running', progress=0.2, engines=[])
        manifest.write_text(json.dumps(saved), encoding='utf-8')
        record = next(m for m in model_library.status(self.root) if m['sha256'] == self.sha)
        self.assertEqual(record['state'], 'failed')
        self.assertIn('中断', record['error'])
        self.assertEqual(model_library.load(self.sha, self.root)['state'], 'failed')

    def test_failed_export_keeps_a_readable_error(self):
        """导出失败只记录在模型库上：state=failed、带原因、没有 engine 可用。"""
        def broken(entry, root=None, half=True):
            raise ValueError('TensorRT 导出失败')

        info = model_library.receive(self.data(), root=self.root, exporter=broken, wait=True)
        self.assertEqual(info['state'], 'failed')
        self.assertIn('TensorRT 导出失败', info['error'])
        self.assertEqual(info['engines'], [])
        self.assertIsNone(model_library.engine_for(self.sha, 640, self.root))

    def test_binding_reuses_library_engine_only_at_the_same_input_size(self):
        """工位绑定按指纹与输入尺寸到模型库拿 engine：尺寸一致才复用，不一致返回 None。"""
        model_library.receive(self.data(), root=self.root, exporter=fake_exporter, wait=True)
        binding = {'id': 'demo', 'version': 1, 'models': {
            'nut': {'kind': 'detector', 'sha256': self.sha, 'predict': {'imgsz': 640}}}}
        runtime = deploy.tensorrt_runtime(binding, self.root)
        self.assertEqual(runtime, {'device': 'cuda:0',
                                   'engines': {'nut': f'models/library/{self.sha}/nut/nut.engine'}})
        binding['models']['nut']['predict']['imgsz'] = 320
        self.assertIsNone(deploy.tensorrt_runtime(binding, self.root))

    def test_binding_without_library_engine_returns_none(self):
        """绑定里的模型没在模型库转过时返回 None，调用方保留原引擎。"""
        binding = {'id': 'demo', 'version': 1, 'models': {
            'nut': {'kind': 'detector', 'sha256': 'a' * 64, 'predict': {'imgsz': 640}}}}
        self.assertIsNone(deploy.tensorrt_runtime(binding, self.root))

    def test_delete_removes_weights_and_engines(self):
        """删除模型库里的指纹：权重、engine 与记录一起删掉。"""
        model_library.receive(self.data(), root=self.root, exporter=fake_exporter, wait=True)
        result = model_library.delete(self.sha, root=self.root)
        self.assertEqual(result['removed'], [f'models/library/{self.sha}'])
        self.assertFalse((self.root / 'models/library' / self.sha).exists())
        self.assertIsNone(model_library.load(self.sha, self.root))

    def test_delete_is_refused_while_a_published_binding_uses_it(self):
        """已发布绑定还引用这个指纹时拒绝删除：engine 可能正被工位使用。"""
        model_library.receive(self.data(), root=self.root, exporter=fake_exporter, wait=True)
        path = self.root / 'config/pushed/published/bindings/demo/v3.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'id': 'demo', 'version': 3, 'models': {'nut': {'sha256': self.sha}}}),
                        encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '还有工位绑定在用这个模型（demo v3）'):
            model_library.delete(self.sha, root=self.root)
        self.assertTrue(model_library.engine_for(self.sha, 640, self.root).is_file(), '拒绝时什么都不删')

    def test_delete_missing_sha_is_idempotent(self):
        """没收到过的指纹删除不算错（PC 重复删除可放心），指纹格式不对仍然拒绝。"""
        self.assertEqual(model_library.delete(self.sha, root=self.root)['removed'], [])
        with self.assertRaises(ValueError):
            model_library.delete('abc', root=self.root)

    def test_manual_copies_are_listed_with_file_flags(self):
        """手动拷贝进来的文件没有 manifest 也列出：pt/onnx 各自是否存在，只有 onnx 标成 onnx。"""
        sha = hashlib.sha256(b'manual weights').hexdigest()
        pt = self.root / 'models/library' / sha / 'manual' / 'manual.pt'
        pt.parent.mkdir(parents=True, exist_ok=True)
        pt.write_bytes(b'manual weights')
        (pt.parent / 'manual.onnx').write_bytes(b'onnx bytes')
        records = model_library.status(self.root)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual((record['sha256'], record['name'], record['manual'], record['state']),
                         (sha, 'manual', True, 'files'))
        self.assertEqual(record['files'], {'pt': True, 'onnx': True, 'engine': False})
        onnx_only = self.root / 'models/library/manual-only/only.onnx'
        onnx_only.parent.mkdir(parents=True, exist_ok=True)
        onnx_only.write_bytes(b'only onnx')
        records = model_library.status(self.root)
        found = next(r for r in records if r['name'] == 'only')
        self.assertEqual((found['state'], found['files']['pt'], found['files']['onnx']), ('onnx', False, True))
        self.assertEqual(found['sha256'], hashlib.sha256(b'only onnx').hexdigest())
        self.assertEqual(found['onnxSha256'], found['sha256'])

    def test_manifest_records_report_which_files_exist(self):
        model_library.receive(self.data(onnxBase64=base64.b64encode(b'onnx payload').decode()),
                              root=self.root, exporter=fake_exporter, wait=True)
        records = model_library.status(self.root)
        self.assertEqual(records[0]['files'], {'pt': True, 'onnx': True, 'engine': True})

    def test_manual_copy_can_be_adopted_and_converted(self):
        pt = self.root / 'models/library' / self.sha / 'copied' / 'copied.pt'
        pt.parent.mkdir(parents=True, exist_ok=True)
        pt.write_bytes(self.payload)
        self.assertIsNone(model_library.load(self.sha, self.root))
        queued = model_library.start_convert(self.sha, root=self.root, exporter=fake_exporter, task='detect', wait=True)
        self.assertEqual(queued['state'], 'done', queued.get('error'))
        self.assertEqual(queued['path'], f'models/library/{self.sha}/copied/copied.pt')
        engine = self.root / f'models/library/{self.sha}/copied/copied.engine'
        self.assertTrue(engine.is_file())
        self.assertEqual(model_library.engine_for(self.sha, 640, self.root), engine)

    def test_onnx_only_manual_copy_cannot_convert(self):
        sha = hashlib.sha256(b'only onnx').hexdigest()
        path = self.root / 'models/library/manual-only/only.onnx'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'only onnx')
        with self.assertRaisesRegex(ValueError, '只有 ONNX'):
            model_library.start_convert(sha, root=self.root)
        self.assertIsNone(model_library.load(sha, self.root), '拒绝时不落 manifest')

    def test_convert_route_uses_locate_and_rejects_onnx_only(self):
        from unittest import mock
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with TestClient(create_edge_app(data=self.tmp / 'api')) as client:
            with mock.patch.object(model_library, 'locate',
                                   return_value={'sha256': self.sha, 'files': {'pt': False, 'onnx': True}}):
                response = client.post('/api/edge/models/convert', json={'sha256': self.sha})
            self.assertEqual(response.status_code, 400)
            self.assertIn('只有 ONNX', response.text)
            queued = {'sha256': self.sha, 'state': 'queued', 'filename': 'nut.pt'}
            with mock.patch.object(model_library, 'locate',
                                   return_value={'sha256': self.sha, 'files': {'pt': True, 'onnx': False}}), \
                    mock.patch.object(model_library, 'start_convert', return_value=queued) as started:
                response = client.post('/api/edge/models/convert', json={'sha256': self.sha})
            self.assertEqual(response.status_code, 200, response.text)
            started.assert_called_once()
            self.assertEqual(response.json()['model']['state'], 'queued')

    def test_routes_list_models_and_validate_sha(self):
        """列表接口初始为空；非法指纹返回 400，没上传过的指纹返回 404，删除不存在的指纹 200 空结果。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with TestClient(create_edge_app(data=self.tmp / 'api')) as client:
            self.assertEqual(client.get('/api/edge/models').json(), {'models': []})
            self.assertEqual(client.get('/api/edge/models/abc').status_code, 400)
            self.assertEqual(client.get(f'/api/edge/models/{self.sha}').status_code, 404)
            response = client.delete(f'/api/edge/models/{self.sha}')
            self.assertEqual((response.status_code, response.json()['removed']), (200, []))


if __name__ == '__main__':
    unittest.main()
