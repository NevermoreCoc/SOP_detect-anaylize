"""Demo node states come from the kernel; the renderer only maps them to display states (no video)."""
import unittest

from render_demo_video import banner_text, build_run, current, judge, node_states, node_thumb_source
from sop_analysis import Event

ATOMS = {'tool.dip': {'name': '蘸取'}, 'surface.mark': {'name': '作标记'}, 'inspect.orbit': {'name': '环绕检查'}}
RECIPE = {'schemaVersion': 'sop.recipe.v2', 'id': 'r', 'version': 1, 'roles': {
    'can': '罐', 'couplings': '接头', 'indicator': '指示器', 'body': '本体'}, 'cards': [{'id': 'c', 'title': '6', 'checks': [
        {'id': 'orbit', 'atom': 'inspect.orbit', 'subject': 'hand', 'targets': 'body',
         'requirement': {'type': 'count', 'count': 2}},
        {'id': 'dip', 'atom': 'tool.dip', 'subject': 'pen', 'targets': 'can', 'requirement': {'type': 'count', 'count': 1}},
        {'id': 'mark-c', 'atom': 'surface.mark', 'subject': 'marker', 'targets': 'couplings',
         'requirement': {'type': 'coverage'}, 'requires': [{'from': ['dip'], 'scope': 'all'}]},
        {'id': 'mark-i', 'atom': 'surface.mark', 'subject': 'marker', 'targets': 'indicator',
         'requirement': {'type': 'coverage'}, 'evidenceSources': ['manual']}]}]}
BINDING = {'schemaVersion': 'sop.binding.v1', 'id': 'b', 'version': 1, 'recipeId': 'r',
           'sources': [{'id': 'cam'}], 'roles': {'can': ['can'], 'couplings': ['A', 'B'], 'indicator': ['I'],
                                                'body': ['tank']},
           'targetNames': {'B': '接头B'}}
ADAPTER = {'evidenceLevel': 'as_reported', 'idleLabels': [], 'labels': {
    '14': {'action': 'tool.dip', 'subject': 'pen', 'targetRole': 'can'},
    '11': {'action': 'surface.mark', 'subject': 'marker', 'targetRole': 'couplings'},
    '12': {'action': 'surface.mark', 'subject': 'marker', 'targetRole': 'indicator'}}}
SPEC = {'start_s': 0, 'end_s': 10, 'cycleStartObserved': True,
        'sources': [{'path': 'a', 'labels': [14], 'trusted': True}, {'path': 'b', 'labels': [11, 12], 'trusted': False}],
        'nodes': [{'check': 'dip', 'name': '蘸漆', 'banner': '工步6 · 蘸漆', 'showCount': True},
                  {'check': 'mark-c', 'name': '接头B', 'target': 'B', 'banner': '工步6 · 接头标记', 'showTarget': True},
                  {'check': 'mark-i', 'name': '指示器'}, {'check': 'orbit', 'name': '两圈'}]}
EVENTS = [[Event('v', 1, 2, 14, status='candidate', completed_units=1, completed=True)],
          [Event('v', 3, 4, 11, status='candidate', target_id='B'), Event('v', 3.5, 6.5, 11, status='candidate'),
           Event('v', 7, 8, 12, status='candidate')]]


def states_at(run, t):
    return node_states(SPEC, run, judge(run, t), t)


class DemoStateTests(unittest.TestCase):
    def setUp(self):
        self.run = build_run(SPEC, RECIPE, BINDING, ADAPTER, ATOMS, EVENTS)

    def test_kernel_attributes_every_observation(self):
        self.assertEqual(sorted(self.run['step'].values()), ['dip', 'mark-c', 'mark-c', 'mark-i'])
        self.assertEqual(self.run['recognizable'], {'dip', 'mark-c', 'mark-i'})

    def test_progression(self):
        self.assertEqual(states_at(self.run, 0.5), ['idle', 'idle', 'manual', 'unsupported'])
        self.assertEqual(states_at(self.run, 1.5), ['active', 'idle', 'manual', 'unsupported'])
        self.assertEqual(states_at(self.run, 3.2), ['done', 'active', 'manual', 'unsupported'])
        # An untrusted candidate never turns green, only "待确认".
        self.assertEqual(states_at(self.run, 9), ['done', 'candidate', 'manual', 'unsupported'])

    def test_untrusted_dip_is_not_done(self):
        spec = {**SPEC, 'sources': [{**SPEC['sources'][0], 'trusted': False}, SPEC['sources'][1]]}
        run = build_run(spec, RECIPE, BINDING, ADAPTER, ATOMS, EVENTS)
        self.assertEqual(node_states(spec, run, judge(run, 9), 9)[0], 'candidate')

    def test_banner_and_current(self):
        o, node = current(SPEC, self.run, 3.7)
        self.assertEqual(banner_text(node, o, BINDING['targetNames']), '工步6 · 接头标记 · 接头B')
        o, node = current(SPEC, self.run, 5)
        self.assertEqual(banner_text(node, o, BINDING['targetNames']), '工步6 · 接头标记 · 位置未知')
        o, node = current(SPEC, self.run, 1.5)
        self.assertEqual(banner_text(node, o, {}), '工步6 · 蘸漆（第1次）')
        self.assertIsNone(current(SPEC, self.run, 2.5))

    def test_thumbnail_follows_longest_finished_observation(self):
        node = {'check': 'mark-c'}
        captured = {o['id']: None for o in self.run['observations']}
        self.assertEqual(node_thumb_source(node, self.run, 4.5, captured)['start_s'], 3)
        self.assertEqual(node_thumb_source(node, self.run, 7, captured)['start_s'], 3.5)
        self.assertIsNone(node_thumb_source(node, self.run, 7, {}))

    def test_unknown_check_is_rejected(self):
        spec = {**SPEC, 'nodes': [{'check': 'nope', 'name': 'x'}]}
        with self.assertRaisesRegex(ValueError, '不存在的检查项'):
            build_run(spec, RECIPE, BINDING, ADAPTER, ATOMS, EVENTS)


if __name__ == '__main__':
    unittest.main()
