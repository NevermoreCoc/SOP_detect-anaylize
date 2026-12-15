"""Demo nodes come from the recipe and their states from the kernel; the renderer only maps them (no video)."""
import json
import unittest

import app.configs as sop_configs
from app.project_config import ROOT
from app.analysis.sop_run_view import banner_text, build_run, current, judge, node_info, node_states, node_thumb_source, timeline

RECIPE = sop_configs.load('recipes', 'oil-tank', 4)
BINDING = sop_configs.load('bindings', 'oil-tank-station40-reference', 3)
ATOMS = json.loads((ROOT / 'config/atoms/library.v1.json').read_text(encoding='utf-8'))['atoms']
SOURCE = BINDING['sources'][0]['id']
SPEC = {'start_s': 0, 'end_s': 10, 'cycleStartObserved': True,
        'nodes': [{'check': 'dip'}, {'check': 'mark-couplings', 'target': 'coupling_B', 'name': '6 接头B标记'},
                  {'check': 'mark-indicator'}, {'check': 'inspect-body'}]}


def obs(id, check, start, end, target=None, options=(), trusted=False, units=None, completed=None):
    c = next(c for card in RECIPE['cards'] for c in card['checks'] if c['id'] == check)
    return {'id': id, 'check': check, 'source': SOURCE, 'start_s': start, 'end_s': end, 'action': c['atom'],
            'subject': c['subject'], 'target': target, 'targetOptions': list(options), 'trusted': trusted,
            'status': 'development' if trusted else 'candidate', 'units': units, 'completed': completed}


OBSERVATIONS = [obs('d1', 'dip', 1, 2, 'paint_can', trusted=True, units=1, completed=True),
                obs('m1', 'mark-couplings', 3, 4, 'coupling_B'),
                obs('m2', 'mark-couplings', 3.5, 6.5, options=('coupling_A', 'coupling_B')),
                obs('i1', 'mark-indicator', 7, 8, 'indicator')]


def states_at(run, t):
    return node_states(run, judge(run, t), t)


class DemoStateTests(unittest.TestCase):
    def setUp(self):
        self.run = build_run(SPEC, RECIPE, BINDING, ATOMS, OBSERVATIONS)

    def test_nodes_and_display_come_from_the_recipe(self):
        info = node_info(RECIPE, BINDING)
        self.assertEqual(info['tighten-indicator']['name'], '4b 紧固指示器')
        self.assertEqual(info['tighten-indicator']['objects'], ['wrench', 'indicatorHead', 'indicator', 'tank'])
        self.assertTrue(info['dip']['showPen'] and info['dip']['showCount'])
        self.assertTrue(info['mark-couplings']['showTarget'])
        all_nodes = build_run({**SPEC, 'nodes': []}, RECIPE, BINDING, ATOMS, OBSERVATIONS)['nodes']
        self.assertEqual(len(all_nodes), 13)

    def test_kernel_attributes_every_observation(self):
        self.assertEqual(self.run['step'], {'d1': 'dip', 'm1': 'mark-couplings', 'm2': 'mark-couplings',
                                            'i1': 'mark-indicator'})

    def test_progression(self):
        self.assertEqual(states_at(self.run, 0.5), ['idle', 'idle', 'manual', 'unsupported'])
        self.assertEqual(states_at(self.run, 1.5), ['active', 'idle', 'manual', 'unsupported'])
        self.assertEqual(states_at(self.run, 3.2), ['done', 'active', 'manual', 'unsupported'])
        # An untrusted candidate never turns green, only "待确认".
        self.assertEqual(states_at(self.run, 9), ['done', 'candidate', 'manual', 'unsupported'])

    def test_untrusted_dip_is_not_done(self):
        observations = [{**OBSERVATIONS[0], 'trusted': False, 'status': 'candidate'}] + OBSERVATIONS[1:]
        run = build_run(SPEC, RECIPE, BINDING, ATOMS, observations)
        self.assertEqual(states_at(run, 9)[0], 'candidate')

    def test_banner_and_current(self):
        o, node = current(self.run, 3.7)
        self.assertEqual(banner_text(node, o, BINDING['targetNames']), '工步6 · 接头标记 · 接头B')
        o, node = current(self.run, 5)
        self.assertEqual(banner_text(node, o, BINDING['targetNames']), '工步6 · 接头标记 · 位置未知')
        o, node = current(self.run, 1.5)
        self.assertEqual(banner_text(node, o, {}), '工步6 · 蘸漆（第1次）')
        self.assertIsNone(current(self.run, 2.5))

    def test_thumbnail_follows_longest_finished_observation(self):
        node = {'check': 'mark-couplings'}
        captured = {o['id']: None for o in OBSERVATIONS}
        self.assertEqual(node_thumb_source(node, self.run, 4.5, captured)['id'], 'm1')
        self.assertEqual(node_thumb_source(node, self.run, 7, captured)['id'], 'm2')
        self.assertIsNone(node_thumb_source(node, self.run, 7, {}))

    def test_timeline_snapshots_leave_in_progress_to_the_player(self):
        snapshots = timeline(self.run)
        self.assertEqual([s['t'] for s in snapshots], [0, 2, 4, 6.5, 8])
        self.assertEqual(snapshots[0]['states'], ['idle', 'idle', 'manual', 'unsupported'])
        self.assertEqual(snapshots[1]['states'], ['done', 'idle', 'manual', 'unsupported'])
        self.assertNotIn('active', [state for s in snapshots for state in s['states']])

    def test_unknown_check_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '不存在的检查项'):
            build_run({**SPEC, 'nodes': [{'check': 'nope'}]}, RECIPE, BINDING, ATOMS, OBSERVATIONS)


if __name__ == '__main__':
    unittest.main()
