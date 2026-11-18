"""Drafts and pair publishing of recipes and station bindings (temp copy of the published configs)."""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import sop_configs
from prototype_sop.config_publish import Drafts, publish

RECIPE_ID, BINDING_ID = 'oil-tank', 'oil-tank-station40-reference'


def checks(recipe):
    return {c['id']: c for card in recipe['cards'] for c in card['checks']}


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        for kind in ('recipes', 'bindings'):
            shutil.copytree(sop_configs.CONFIG_ROOT / kind, self.configs / kind)
        self.drafts = Drafts(self.tmp / 'data')
        self.recipe = sop_configs.load('recipes', RECIPE_ID, None, self.configs)
        self.binding = sop_configs.load('bindings', BINDING_ID, None, self.configs)
        self.latest = self.recipe['version']   # whatever is published now; a publish writes the next one

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_draft_round_trip(self):
        draft = copy.deepcopy(self.recipe)
        draft['title'] = '油箱组件装配（草稿）'
        self.drafts.save('recipes', RECIPE_ID, draft)
        self.assertEqual(self.drafts.load('recipes', RECIPE_ID)['title'], '油箱组件装配（草稿）')
        with self.assertRaisesRegex(ValueError, '标识'):
            self.drafts.save('recipes', 'cover', draft)
        self.drafts.delete('recipes', RECIPE_ID)
        self.assertFalse(self.drafts.exists('recipes', RECIPE_ID))

    def test_new_object_needs_binding_mapping_published_together(self):
        recipe = copy.deepcopy(self.recipe)
        recipe['objects']['gloveBox'] = '手套盒'
        checks(recipe)['wet-pad']['recognition']['frame'].append({'notHeld': {'objects': ['gloveBox']}})
        with self.assertRaisesRegex(ValueError, 'gloveBox 未在工位绑定中映射'):
            publish(recipe=recipe, by='张三', configs=self.configs)
        binding = copy.deepcopy(self.binding)
        binding['objects']['gloveBox'] = {'model': 'parts', 'classes': ['silicone_grease_container']}
        self.drafts.save('recipes', RECIPE_ID, recipe)
        result = publish(recipe=recipe, binding=binding, by='张三', drafts=self.drafts, configs=self.configs)
        self.assertEqual([(w['kind'], w['version']) for w in result['written']],
                         [('recipes', self.latest + 1), ('bindings', 4)])
        published = sop_configs.load('recipes', RECIPE_ID, None, self.configs)
        self.assertEqual((published['version'], published['published']['by'], published['published']['basedOn']),
                         (self.latest + 1, '张三', self.latest))
        self.assertFalse(self.drafts.exists('recipes', RECIPE_ID))
        self.assertEqual(len(result['warnings']), 3)

    def test_unchanged_or_unnamed_publish_is_refused(self):
        with self.assertRaisesRegex(ValueError, '没有改动'):
            publish(recipe=copy.deepcopy(self.recipe), by='张三', configs=self.configs)
        with self.assertRaisesRegex(ValueError, '发布人'):
            publish(recipe=copy.deepcopy(self.recipe), by=' ', configs=self.configs)

    def test_recipe_alone_is_checked_against_its_bindings(self):
        recipe = copy.deepcopy(self.recipe)
        checks(recipe)['dip']['recognition']['debounceFrames'] = 0
        with self.assertRaisesRegex(ValueError, '不能发布：dip 的去抖帧数'):
            publish(recipe=recipe, by='张三', configs=self.configs)

    def test_binding_alone_keeps_versions_immutable(self):
        binding = copy.deepcopy(self.binding)
        binding['recognitionDefaults']['debounceFrames'] = 3
        result = publish(binding=binding, by='李四', configs=self.configs)
        self.assertEqual(result['written'][0]['version'], 4)
        self.assertEqual(sop_configs.load('bindings', BINDING_ID, 3, self.configs)['recognitionDefaults']['debounceFrames'], 2)
        binding['recognitionDefaults']['debounceFrames'] = 4
        self.assertEqual(publish(binding=binding, by='李四', configs=self.configs)['written'][0]['version'], 5)


class ConfigApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from prototype_sop.platform_store import Store
        from prototype_sop.server import create_app
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        for kind in ('recipes', 'bindings'):
            shutil.copytree(sop_configs.CONFIG_ROOT / kind, self.configs / kind)
        self.reads = 0

        def vocabulary(binding, model):
            self.reads += 1
            return ['torque_wrench', 'tank'] if model == 'parts' else ['wrench_head_coupling']
        self.client = TestClient(create_app(Store(self.tmp / 'data'), configs=self.configs, start_worker=False,
                                            vocabulary=vocabulary))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_draft_publish_and_classes_over_http(self):
        recipe = self.client.get(f'/api/configs/recipes/{RECIPE_ID}/latest').json()
        latest = recipe['version']
        self.assertEqual(self.client.get(f'/api/configs/recipes/{RECIPE_ID}/draft').status_code, 404)
        recipe['title'] = '油箱组件装配 · 草稿'
        self.assertEqual(self.client.put(f'/api/configs/recipes/{RECIPE_ID}/draft', json=recipe).status_code, 200)
        entry = next(r for r in self.client.get('/api/configs').json()['recipes'] if r['id'] == RECIPE_ID)
        self.assertTrue(entry['hasDraft'])
        refused = self.client.post('/api/configs/publish', json={'recipe': recipe, 'by': ''})
        self.assertEqual(refused.status_code, 400)
        done = self.client.post('/api/configs/publish', json={'recipe': recipe, 'by': '张三'}).json()
        self.assertEqual(done['written'][0]['version'], latest + 1)
        self.assertEqual(self.client.get(f'/api/configs/recipes/{RECIPE_ID}/draft').status_code, 404)
        classes = self.client.get(f'/api/models/{BINDING_ID}/3/parts/classes').json()
        self.client.get(f'/api/models/{BINDING_ID}/3/parts/classes')
        self.assertEqual((classes, self.reads), (['torque_wrench', 'tank'], 1))
        self.assertEqual(self.client.get(f'/api/models/{BINDING_ID}/3/nope/classes').status_code, 404)

    def test_layout_is_saved_outside_versions(self):
        self.assertEqual(self.client.get(f'/api/layouts/{RECIPE_ID}').json()['nodes'], {})
        saved = self.client.put(f'/api/layouts/{RECIPE_ID}', json={'nodes': {'dip': {'x': 10.04, 'y': -3}}}).json()
        self.assertEqual(saved['nodes'], {'dip': {'x': 10.0, 'y': -3.0}})
        self.assertEqual(self.client.get(f'/api/layouts/{RECIPE_ID}').json()['nodes']['dip'], {'x': 10.0, 'y': -3.0})
        before = sop_configs.versions('recipes', RECIPE_ID, self.configs)
        self.assertEqual(self.client.get(f'/api/layouts/{RECIPE_ID}').json()['nodes']['dip'], {'x': 10.0, 'y': -3.0})
        self.assertEqual(sop_configs.versions('recipes', RECIPE_ID, self.configs), before)   # no new recipe version
        bad = self.client.put(f'/api/layouts/{RECIPE_ID}', json={'nodes': {'dip': {'x': 'a', 'y': 1}}})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.put('/api/layouts/a.b', json={'nodes': {}}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
