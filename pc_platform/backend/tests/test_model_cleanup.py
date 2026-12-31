"""删除上传的模型：对象占用检查、先删 Orin 再删 PC、记录清理，以及失败时保留 PC 权重。

权重与 Orin 都是假的：remover 只是记下被删的地址，不真的发请求。
"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.models import cleanup, dispatch, notes
from app.storage import Store

ZIP = b'PK\x03\x04'
BODY = ZIP + b'n' * 40
REL = 'models/nut/fit/weights/last.pt'
SHA = hashlib.sha256(BODY).hexdigest()


def weigh(root):
    path = Path(root) / REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BODY)
    return path


def binding(objects, sha=SHA, weights=REL):
    return {'id': 'demo', 'version': 1, 'models': {'nut': {'kind': 'detector', 'weights': weights, 'sha256': sha}},
            'objects': objects}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / 'config'
        self.data = self.root / 'data'
        (self.configs / 'bindings').mkdir(parents=True)
        weigh(self.root)

    def publish(self, objects, version=1):
        path = self.configs / 'bindings' / 'demo' / f'v{version}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(binding(objects)), encoding='utf-8')

    def draft(self, objects):
        path = self.data / 'drafts' / 'bindings' / 'demo.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(binding(objects)), encoding='utf-8')


class DeleteTest(Fixture):
    def test_objects_in_the_latest_binding_or_any_draft_block_deletion(self):
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}})
        self.assertEqual(cleanup.in_use(self.configs, self.data, SHA, REL),
                         [{'source': 'published', 'name': 'demo v1', 'binding': 'demo', 'object': 'wrench'}])
        self.draft({'pen': {'model': 'nut', 'classes': ['b']}})
        self.assertEqual([row['source'] for row in cleanup.in_use(self.configs, self.data, SHA, REL)], ['published', 'draft'])
        with self.assertRaisesRegex(ValueError, '还有对象在用这个模型'):
            cleanup.delete(self.root, self.configs, self.data, REL, '张三')
        self.assertTrue((self.root / REL).is_file(), '拒绝时不动权重')

    def test_an_older_published_version_alone_does_not_block(self):
        """旧版本只是历史：最新版本不用这个模型时允许删除。"""
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}}, version=1)
        self.publish({}, version=2)
        self.assertEqual(cleanup.in_use(self.configs, self.data, SHA, REL), [])

    def test_an_identical_copy_elsewhere_does_not_block(self):
        """内容相同但路径不同的另一份权重不算占用：绑定登记的是具体文件。"""
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}})
        copy = 'models/copy/fit/weights/last.pt'
        path = self.root / copy
        path.parent.mkdir(parents=True)
        path.write_bytes(BODY)
        self.assertEqual(cleanup.in_use(self.configs, self.data, SHA, copy), [])
        self.assertTrue(cleanup.delete(self.root, self.configs, self.data, copy, '张三')['name'])

    def test_delete_removes_edges_first_then_the_pc_upload(self):
        dispatch.record(SHA, self.data, path=REL, name='nut', url='http://a:8780', model={'state': 'done'})
        dispatch.record(SHA, self.data, path=REL, name='nut', url='http://b:8780', model={'state': 'done'})
        notes.save(self.data, SHA, '旧油箱模型', '张三')
        removed = []

        def remover(url, sha, token=None):
            removed.append((url, sha))
            return {'removed': []}

        result = cleanup.delete(self.root, self.configs, self.data, REL, '张三', remover=remover)
        self.assertEqual(sorted(removed), [('http://a:8780', SHA), ('http://b:8780', SHA)])
        self.assertEqual(result['edges'], ['http://a:8780', 'http://b:8780'])
        self.assertFalse((self.root / 'models/nut').exists(), '上传目录整个删掉')
        self.assertEqual(dispatch.remotes(SHA, self.data), [], '下发记录跟着清掉')
        self.assertEqual(notes.load(self.data), {}, '介绍记录跟着清掉')

    def test_a_failing_edge_keeps_the_pc_weights(self):
        dispatch.record(SHA, self.data, path=REL, name='nut', url='http://a:8780', model={'state': 'done'})

        def broken(url, sha, token=None):
            raise ValueError('连不上 Orin http://a:8780')

        with self.assertRaisesRegex(ValueError, 'PC 上的权重已保留'):
            cleanup.delete(self.root, self.configs, self.data, REL, '张三', remover=broken)
        self.assertTrue((self.root / REL).is_file())

    def test_a_remaining_copy_keeps_the_note_and_dispatch_records(self):
        """删掉一份拷贝时，同指纹的另一份还在，介绍与下发记录要保留给那一份用。"""
        copy = 'models/copy/fit/weights/last.pt'
        path = self.root / copy
        path.parent.mkdir(parents=True)
        path.write_bytes(BODY)
        notes.save(self.data, SHA, '油箱与接头', '张三')
        dispatch.record(SHA, self.data, path=copy, name='copy', url='http://a:8780', model={'state': 'done'})
        cleanup.delete(self.root, self.configs, self.data, copy, '张三', remover=lambda *a, **k: {'removed': []})
        self.assertEqual(notes.load(self.data)[SHA]['note'], '油箱与接头')
        self.assertEqual(dispatch.remotes(SHA, self.data), ['http://a:8780'])

    def test_the_last_copy_takes_its_records_away(self):
        notes.save(self.data, SHA, '油箱与接头', '张三')
        cleanup.delete(self.root, self.configs, self.data, REL, '张三')
        self.assertEqual(notes.load(self.data), {})
        self.assertEqual(dispatch.remotes(SHA, self.data), [])

    def test_manual_copies_are_deleted_without_removing_parent_dirs(self):
        root = Path(self.root)
        pt = root / 'models' / 'loose.pt'
        onnx = root / 'models' / 'loose.onnx'
        pt.write_bytes(b'pt')
        onnx.write_bytes(b'onnx')
        cleanup.delete(self.root, self.configs, self.data, 'models/loose.pt', '张三',
                       remover=lambda *a, **k: {'removed': []})
        self.assertFalse(pt.exists())
        self.assertFalse(onnx.exists())
        self.assertTrue((root / 'models').is_dir(), '不能把 models 目录本身删掉')
        only = root / 'models' / 'only.onnx'
        only.write_bytes(b'only')
        cleanup.delete(self.root, self.configs, self.data, 'models/only.onnx', '张三',
                       remover=lambda *a, **k: {'removed': []})
        self.assertFalse(only.exists())

    def test_model_can_be_deleted(self):
        """模型库中的模型可以删除：删掉整个训练目录。"""
        path = self.root / 'models/detector_a/fit/weights/last.pt'
        path.parent.mkdir(parents=True)
        path.write_bytes(ZIP + b't' * 8)
        result = cleanup.delete(self.root, self.configs, self.data, 'models/detector_a/fit/weights/last.pt', '张三')
        self.assertEqual(result['name'], 'detector_a')
        self.assertFalse((self.root / 'models/detector_a').exists(), '模型目录整个删掉')


class ReleaseTest(Fixture):
    def test_release_unmaps_only_this_object_from_the_draft(self):
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']},
                      'pen': {'model': 'nut', 'classes': ['b']}})
        result = cleanup.release(self.configs, self.data, REL, 'wrench', 'demo')
        self.assertEqual(result['released'][0]['created'], True)
        draft = json.loads((self.data / 'drafts' / 'bindings' / 'demo.json').read_text(encoding='utf-8'))
        self.assertNotIn('wrench', draft['objects'])
        self.assertIn('pen', draft['objects'], '其它对象不受影响')
        self.assertIn('nut', draft['models'], '模型位置本身保留')

    def test_release_updates_an_existing_draft_without_touching_published(self):
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}})
        self.draft({'wrench': {'model': 'nut', 'classes': ['a']}})
        result = cleanup.release(self.configs, self.data, REL, 'wrench', 'demo')
        self.assertEqual(result['released'][0]['created'], False)
        self.assertEqual([(r['source'], r['object']) for r in cleanup.in_use(self.configs, self.data, SHA, REL)],
                         [('published', 'wrench')], '已发布版本还在用，直到发布新版本')
        again = cleanup.release(self.configs, self.data, REL, 'wrench', 'demo')
        self.assertTrue(again['released'][0]['already'])
        with self.assertRaisesRegex(ValueError, '没有找到'):
            cleanup.release(self.configs, self.data, REL, 'ghost', 'demo')


class DeleteApiTest(Fixture):
    def setUp(self):
        super().setUp()
        self.client = TestClient(create_app(store=Store(self.data), configs=self.configs, model_root=self.root,
                                            start_worker=False))

    def test_release_over_http(self):
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}})
        response = self.client.post('/api/models/release',
                                    json={'weights': REL, 'object': 'wrench', 'binding': 'demo'})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body['released'][0]['created'])
        self.assertEqual([row['source'] for row in body['usage']], ['published'],
                         '草稿已解除，已发布版本还在用')
        missing = self.client.post('/api/models/release', json={'weights': REL, 'object': 'ghost'})
        self.assertEqual(missing.status_code, 400)

    def test_delete_over_http(self):
        self.publish({'wrench': {'model': 'nut', 'classes': ['a']}})
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == REL)
        self.assertEqual(listed['usage'], [{'source': 'published', 'name': 'demo v1', 'binding': 'demo',
                                           'object': 'wrench'}],
                         '模型列表带着全平台的占用清单，页面与删除判断一致')
        response = self.client.post('/api/models/delete', json={'weights': REL, 'by': '张三'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('解除这些对象的占用', response.json()['error'])
        self.publish({})
        response = self.client.post('/api/models/delete', json={'weights': REL, 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['name'], 'nut')
