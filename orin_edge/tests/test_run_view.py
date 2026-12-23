"""看板节点来自工艺、节点状态来自内核，view 只负责把两者映射起来。

工艺、绑定与动作库都从 config/pushed/published 读（RECIPE／BINDING 指向已发布版本），
观察是手工拼的合成输入，不是真实录像的识别结果。
边界：只验证呈现映射（节点信息、状态、时间线快照）；判定本身在 edge/judging/kernel.py。
"""
import copy
import copy
import unittest

import edge.tools.config
from edge.records.view import build_run, judge, node_info, node_states, timeline

RECIPE = edge.tools.config.load('recipes', 'oil-tank')
BINDING = edge.tools.config.load('bindings', 'oil-tank-station40-reference')
ATOMS = edge.tools.config.load_library()['atoms']
SOURCE = BINDING['sources'][0]['id']
SPEC = {'start_s': 0, 'end_s': 10, 'cycleStartObserved': True,
        'nodes': [{'check': 'dip'}, {'check': 'mark-couplings', 'target': 'coupling_B', 'name': '6 接头B标记'},
                  {'check': 'mark-indicator'}, {'check': 'install-seal'}]}


def obs(id, check, start, end, target=None, options=(), trusted=False, units=None, completed=None):
    """按工艺里某个检查项拼一条观察（合成输入），动作与对象都取自该检查项。"""
    c = next(c for card in RECIPE['cards'] for c in card['checks'] if c['id'] == check)
    return {'id': id, 'check': check, 'source': SOURCE, 'start_s': start, 'end_s': end, 'action': c['atom'],
            'subject': c['subject'], 'target': target, 'targetOptions': list(options), 'trusted': trusted,
            'status': 'development' if trusted else 'candidate', 'units': units, 'completed': completed}


OBSERVATIONS = [obs('d1', 'dip', 1, 2, 'paint_can', trusted=True, units=1, completed=True),
                obs('m1', 'mark-couplings', 3, 4, 'coupling_B'),
                obs('m2', 'mark-couplings', 3.5, 6.5, options=('coupling_A', 'coupling_B')),
                obs('i1', 'mark-indicator', 7, 8, 'indicator')]


def states_at(run, t):
    """取播放到 t 时刻的各节点状态列表。"""
    return node_states(run, judge(run, t), t)


class ViewStateTest(unittest.TestCase):
    """节点信息与节点状态：内容取自工艺与绑定，状态随播放时间推进。"""

    def setUp(self):
        self.run = build_run(SPEC, RECIPE, BINDING, ATOMS, OBSERVATIONS)

    def test_nodes_and_display_come_from_the_recipe(self):
        """验证节点名称与关注对象取自工艺与绑定；不指定节点时列出全部检查项（数量由已发布工艺决定）。"""
        info = node_info(RECIPE, BINDING)
        self.assertEqual(info['tighten-indicator']['name'], '4b 紧固指示器')
        self.assertEqual(info['tighten-indicator']['objects'], ['wrench', 'indicatorHead', 'indicator', 'tank'])
        self.assertEqual(info['dip']['objects'], ['pen', 'paintCan'])
        all_nodes = build_run({**SPEC, 'nodes': []}, RECIPE, BINDING, ATOMS, OBSERVATIONS)['nodes']
        self.assertEqual(len(all_nodes), sum(len(card['checks']) for card in RECIPE['cards']))

    def test_kernel_attributes_every_observation(self):
        """验证内核把每条观察都归到某个工步，view 只照抄归属结果。"""
        self.assertEqual(self.run['step'], {'d1': 'dip', 'm1': 'mark-couplings', 'm2': 'mark-couplings',
                                            'i1': 'mark-indicator'})

    def test_progression(self):
        """验证状态随播放时间从 idle 依次到 active、done，且候选证据只停在"待确认"。"""
        self.assertEqual(states_at(self.run, 0.5), ['idle', 'idle', 'manual', 'idle'])
        self.assertEqual(states_at(self.run, 1.5), ['active', 'idle', 'manual', 'idle'])
        self.assertEqual(states_at(self.run, 3.2), ['done', 'active', 'manual', 'idle'])
        # 不可信的候选永远不会变成完成，只会显示"待确认"。
        self.assertEqual(states_at(self.run, 9), ['done', 'candidate', 'manual', 'idle'])

    def test_untrusted_dip_is_not_done(self):
        """验证不可信的蘸漆证据在预览里只显示候选，不算完成。"""
        observations = [{**OBSERVATIONS[0], 'trusted': False, 'status': 'candidate'}] + OBSERVATIONS[1:]
        run = build_run(SPEC, RECIPE, BINDING, ATOMS, observations)
        self.assertEqual(states_at(run, 9)[0], 'candidate')

    def test_timeline_snapshots_leave_in_progress_to_the_player(self):
        """验证时间线只在动作结束时刻取快照，进行中的状态留给播放器，所以快照里不出现 active。"""
        snapshots = timeline(self.run)
        self.assertEqual([s['t'] for s in snapshots], [0, 2, 4, 6.5, 8])
        self.assertEqual(snapshots[0]['states'], ['idle', 'idle', 'manual', 'idle'])
        self.assertEqual(snapshots[1]['states'], ['done', 'idle', 'manual', 'idle'])
        self.assertNotIn('active', [state for s in snapshots for state in s['states']])

    def test_check_without_recognition_is_unsupported(self):
        """验证没有识别配置的检查项显示 unsupported（由工艺内容决定，不写死具体检查项）。"""
        recipe = copy.deepcopy(RECIPE)
        for card in recipe['cards']:
            for check in card['checks']:
                if check['id'] == 'install-seal':
                    check.pop('recognition', None)
        run = build_run({**SPEC, 'nodes': [{'check': 'install-seal'}]}, recipe, BINDING, ATOMS, [])
        self.assertEqual(states_at(run, 0.5), ['unsupported'])

    def test_check_without_recognition_is_unsupported(self):
        """验证没有识别配置的检查项显示 unsupported（由工艺内容决定，不写死具体检查项）。"""
        recipe = copy.deepcopy(RECIPE)
        for card in recipe['cards']:
            for check in card['checks']:
                if check['id'] == 'install-seal':
                    check.pop('recognition', None)
        run = build_run({**SPEC, 'nodes': [{'check': 'install-seal'}]}, recipe, BINDING, ATOMS, [])
        self.assertEqual(states_at(run, 0.5), ['unsupported'])

    def test_unknown_check_is_rejected(self):
        """验证节点引用了不存在的检查项时直接抛 ValueError，而不是静默忽略。"""
        with self.assertRaisesRegex(ValueError, '不存在的检查项'):
            build_run({**SPEC, 'nodes': [{'check': 'nope'}]}, RECIPE, BINDING, ATOMS, OBSERVATIONS)


if __name__ == '__main__':
    unittest.main()
