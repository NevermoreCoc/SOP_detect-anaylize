"""模型介绍：用户为自己上传或训练的模型写的一句话说明，按指纹存、随 /api/models 返回、可就地编辑。

只用临时目录里的合成权重，不加载 ultralytics；这里验证存取、长度限制、清除与接口衔接。
"""
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.models import notes
from app.storage import Store

ZIP = b'PK\x03\x04'


def weigh(root, rel='models/nut/fit/weights/last.pt'):
    """在临时模型根里放一份假权重，返回它相对模型根的路径。"""
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ZIP + b'x' * 32)
    return rel


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sha = 'a' * 64

    def test_save_load_and_clear(self):
        entry = notes.save(self.root, self.sha, '  油箱检测 v1，夜班现场数据  ', '张三', 'models/a/fit/weights/last.pt')
        self.assertEqual((entry['note'], entry['by'], entry['path']),
                         ('油箱检测 v1，夜班现场数据', '张三', 'models/a/fit/weights/last.pt'))
        self.assertEqual(notes.load(self.root)[self.sha]['note'], '油箱检测 v1，夜班现场数据')
        notes.save(self.root, self.sha, '', '张三')
        self.assertEqual(notes.load(self.root), {}, '空介绍等于清除')

    def test_rejects_bad_sha_and_long_text(self):
        with self.assertRaises(ValueError):
            notes.save(self.root, 'abc', '介绍')
        with self.assertRaises(ValueError):
            notes.save(self.root, self.sha, '字' * 201)

    def test_annotate_puts_the_note_on_the_model(self):
        notes.save(self.root, self.sha, '拿来识别笔头', '李四')
        models = notes.annotate([{'sha256': self.sha}, {'sha256': 'b' * 64}], self.root)
        self.assertEqual((models[0]['note'], models[0]['noteBy']), ('拿来识别笔头', '李四'))
        self.assertEqual((models[1]['note'], models[1]['noteBy']), ('', ''), '没有写介绍的模型给空串')


class NotesApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        configs = self.root / 'config'
        (configs / 'bindings').mkdir(parents=True)
        app = create_app(store=Store(self.root / 'store'), configs=configs, model_root=self.root, start_worker=False)
        self.client = TestClient(app)
        self.weights = weigh(self.root)

    def test_note_can_be_written_read_and_cleared_over_http(self):
        response = self.client.put('/api/models/note', json={'weights': self.weights, 'note': '识别油箱与接头', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['note'], '识别油箱与接头')
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == self.weights)
        self.assertEqual((listed['note'], listed['noteBy']), ('识别油箱与接头', '张三'))
        self.client.put('/api/models/note', json={'weights': self.weights, 'note': '', 'by': '张三'})
        listed = next(m for m in self.client.get('/api/models').json()['models'] if m['path'] == self.weights)
        self.assertEqual(listed['note'], '')

    def test_unknown_model_is_refused(self):
        response = self.client.put('/api/models/note', json={'weights': 'nope.pt', 'note': 'x'})
        self.assertEqual(response.status_code, 400)


if __name__ == '__main__':
    unittest.main()
