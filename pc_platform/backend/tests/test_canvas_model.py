"""Canvas connection rules agree with the kernel; the canvas' own JS tests run under node when it is installed."""
import copy
import json
import shutil
import subprocess
import unittest

import app.configs as sop_configs
from app.project_config import ROOT
from app.kernel import recipe_errors

CANVAS = ROOT.parent / 'frontend/canvas'
CASES = json.loads((CANVAS / 'test/connect_cases.json').read_text(encoding='utf-8'))
ATOMS = json.loads((ROOT / 'config/atoms/library.v1.json').read_text(encoding='utf-8'))['atoms']


def with_edge(recipe, source, target, scope):
    """The same normalization as graph_model.addEdge: one requirement group per scope, 'all' first."""
    recipe = copy.deepcopy(recipe)
    check = next(c for card in recipe['cards'] for c in card['checks'] if c['id'] == target)
    groups = {g['scope']: list(g['from']) for g in check.get('requires', [])}
    groups.setdefault(scope, []).append(source)
    check['requires'] = [{'from': groups[s], 'scope': s} for s in ('all', 'same_target') if groups.get(s)]
    return recipe


class CanvasRulesTests(unittest.TestCase):
    def test_kernel_agrees_with_canvas_cases(self):
        recipe = sop_configs.load('recipes', *CASES['recipe'])
        binding = sop_configs.load('bindings', *CASES['binding'])
        self.assertEqual(recipe_errors(recipe, binding, ATOMS), [])
        for case in CASES['cases']:
            errors = recipe_errors(with_edge(recipe, case['source'], case['target'], case['scope']), binding, ATOMS)
            self.assertEqual(not errors, case['ok'], f"{case['source']} → {case['target']} ({case['scope']}): {errors}")

    def test_same_target_parent_without_shared_targets_is_refused(self):
        recipe = sop_configs.load('recipes', 'oil-tank', 4)
        binding = sop_configs.load('bindings', 'oil-tank-station40-reference', 3)
        errors = recipe_errors(with_edge(recipe, 'dip', 'tighten-couplings', 'same_target'), binding, ATOMS)
        self.assertTrue(any('前置会被忽略' in e for e in errors), errors)

    @unittest.skipUnless(shutil.which('node'), '需要 Node 才能运行画布的 JS 测试')
    def test_canvas_js_tests(self):
        result = subprocess.run(['node', '--test', 'test/graph_model.test.mjs'], cwd=CANVAS, capture_output=True,
                                text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
