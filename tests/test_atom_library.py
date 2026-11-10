"""The action library: append-only additions, a config root's own copy, and runs keeping the actions they used."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import sop_configs


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / 'atoms').mkdir()
        shutil.copy(sop_configs.LIBRARY_PATH, self.root / 'atoms/library.v1.json')
        self.before = sop_configs.LIBRARY_PATH.read_bytes()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.assertEqual(sop_configs.LIBRARY_PATH.read_bytes(), self.before, 'the project library is never touched by tests')

    def test_a_config_root_with_its_own_library_uses_it(self):
        self.assertEqual(sop_configs.library_path(self.root), self.root / 'atoms/library.v1.json')
        self.assertEqual(sop_configs.library_path(), sop_configs.LIBRARY_PATH)

    def test_actions_are_appended_with_a_new_subject_and_the_version_goes_up(self):
        start = sop_configs.load_library(self.root)
        atom_id, atom = sop_configs.add_atom('涂抹硅脂', '在O型圈上涂一层硅脂', '处', 'coverage', None, '张三', '硅脂', self.root)
        after = sop_configs.load_library(self.root)
        self.assertEqual(atom_id, 'custom.a1')
        self.assertEqual((atom['defaultSubject'], after['subjects']['custom_1']), ('custom_1', '硅脂'))
        self.assertEqual(after['version'], start['version'] + 1)
        self.assertEqual({k: v for k, v in after['atoms'].items() if k != atom_id}, start['atoms'], 'existing actions unchanged')
        second, _ = sop_configs.add_atom('检查硅脂', '', '次', 'count', 'custom_1', '张三', root=self.root)
        self.assertEqual(second, 'custom.a2')

    def test_mistakes_are_refused(self):
        add = lambda **k: sop_configs.add_atom(**{'name': '涂抹硅脂', 'description': '', 'unit': '处', 'mode': 'coverage',  # noqa: E731
                                                   'subject': 'seal', 'by': '张三', 'root': self.root, **k})
        with self.assertRaisesRegex(ValueError, '已有“安装”'):
            add(name='安装')
        with self.assertRaisesRegex(ValueError, '完成方式'):
            add(mode='twice')
        with self.assertRaisesRegex(ValueError, '添加人'):
            add(by=' ')
        with self.assertRaisesRegex(ValueError, '不在动作库'):
            add(subject='nope')
        with self.assertRaisesRegex(ValueError, '已存在'):
            add(subject=None, subject_name='密封圈')

    def test_the_service_adds_to_its_config_roots_library(self):
        from fastapi.testclient import TestClient
        from prototype_sop.platform_store import Store
        from prototype_sop.server import create_app
        for kind in ('recipes', 'bindings'):
            shutil.copytree(sop_configs.CONFIG_ROOT / kind, self.root / kind)
        client = TestClient(create_app(Store(self.root / 'data'), configs=self.root, start_worker=False))
        response = client.post('/api/library/atoms', json={'name': '涂抹硅脂', 'unit': '处', 'mode': 'coverage',
                                                           'subjectName': '硅脂', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('custom.a1', client.get('/api/library').json()['atoms'])
        recipe = sop_configs.load('recipes', 'oil-tank', root=self.root)
        recipe['cards'][0]['checks'].append({'id': 'grease', 'title': '涂硅脂', 'atom': 'custom.a1', 'subject': 'custom_1',
                                             'targets': 'seal', 'requirement': {'type': 'coverage'}, 'requires': []})
        binding = sop_configs.load('bindings', 'oil-tank-station40-reference', root=self.root)
        self.assertEqual(client.post('/api/validate', json={'recipe': recipe, 'binding': binding}).json()['errors'], [],
                         'the new action is known to validation')


class RunSnapshotTests(unittest.TestCase):
    def test_a_run_keeps_the_actions_its_recipe_used(self):
        from prototype_sop import run_pipeline
        self.assertEqual(run_pipeline.atoms({'atoms': {'x.y': {'name': '旧动作'}}}), {'x.y': {'name': '旧动作'}})
        self.assertIn('assemble.install', run_pipeline.atoms({}), 'older runs fall back to the project library')


if __name__ == '__main__':
    unittest.main()
