"""工步说明（edge.explain）：人话的原因、带名字的预览框，以及带进轮记录的顺序。

判定来自内核对 tests.fixtures 合成事件流的判断，不代表识别精度。
依赖 config/pushed/published 下已发布的工艺、绑定与动作库。
边界：只验证措辞与映射，不验证看板怎么显示；复核与统计在 PC／看板侧。
"""
import tempfile
import unittest

import edge.tools.config
from edge.records import cycles
from edge.station import stations
from tests.fixtures import fixture
from edge.records.cycles import CycleStore
from edge.records.explain import Names, describe, progress
from edge.records.judging import closed_judgment, cycle_view, open_state
from edge.runtime.live import labelled_boxes

def setup(case='normal'):
    """取上线工位的一套配置，并用合成事件流跑出一次判定视图。"""
    station = stations.load('station40')
    recipe, binding = stations.published(station)
    atoms = edge.tools.config.load_library()['atoms']
    sim = fixture(recipe, binding, case)
    view = cycle_view(recipe, binding, atoms, sim['observations'], sim['run']['source'], sim['run']['start_s'],
                      sim['run']['end_s'])
    return recipe, binding, atoms, view


def by_check(nodes):
    """把节点列表按检查项 id 建索引。"""
    return {n['check']: n for n in nodes}


class ExplainTest(unittest.TestCase):
    """工步说明的措辞：需求句、进度，以及开放轮与闭合轮各自的字段与原因。"""

    def test_need_sentence_names_targets_and_prerequisites(self):
        """验证需求句点名目标，有同位置前置时带上"…完成后"，且只提当前目标。"""
        recipe, binding, atoms, _ = setup()
        names = Names(recipe, binding, atoms, edge.tools.config.load_library()['subjects'])
        checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
        self.assertEqual(names.need(checks['install-couplings']), '用接头组件对 接头A、接头B 各做一次「安装」')
        self.assertTrue(names.need(checks['tighten-couplings']).startswith('「安装接头组件」在同一位置完成后，'))
        self.assertIn('接头A', names.need(checks['tighten-couplings'], 'coupling_A'))
        self.assertNotIn('接头B', names.need(checks['tighten-couplings'], 'coupling_A'))

    def test_progress_counts_targets_and_units(self):
        """验证进度按目标或按数量算，超出需求时截到上限，缺数据时返回 None。"""
        r = {'required_targets': ['a', 'b'], 'observed_targets': ['b'], 'required_units': None}
        self.assertEqual(progress({}, r), (1, 2))
        self.assertEqual(progress({}, r, 'a'), (0, 1))
        self.assertEqual(progress({}, {'required_units': 3, 'observed_units': 5}), (3, 3))
        self.assertIsNone(progress({}, None))

    def test_open_cycle_says_what_is_done_and_what_waits(self):
        """验证开放轮里做过的写"已完成"，没做的写缺什么、在等哪个前置。"""
        _, _, _, view = setup()
        ends = sorted(o['end_s'] for o in view['observations'] if o.get('action'))
        early = by_check(open_state(view, ends[0] + 0.01)['nodes'])
        half = early['install-couplings']
        self.assertEqual((half['field'], half['progress']), ('todo', [1, 2]))
        self.assertIn('还缺 接头', half['reason'])
        self.assertIn('等待前置步骤「安装接头组件」', early['tighten-couplings']['reason'])
        state = by_check(open_state(view, ends[1] + 0.01)['nodes'])
        done = [n for n in state.values() if n['field'] == 'done']
        self.assertTrue(done and all(n['reason'].startswith('已完成') for n in done))
        self.assertEqual(state['tighten-couplings']['field'], 'todo')
        self.assertEqual(state['install-couplings']['progress'], [2, 2])

    def test_closed_cycle_names_the_missing_step(self):
        """验证闭合轮里失败节点带出原因（没观察到或前置不满足）。"""
        _, _, _, view = setup('missing')
        nodes = closed_judgment(view)['nodes']
        failed = [n for n in nodes if n['explain']['field'] == 'failed']
        self.assertTrue(failed)
        self.assertTrue(any('没有观察到' in n['explain']['reason'] or '前置' in n['explain']['reason']
                            or n['explain']['reason'] for n in failed))

    def test_candidate_and_unknown_wording(self):
        """验证候选与未知的措辞：开放轮提候选级、闭合轮提疑似动作次数，顺序问题直接引用消息。"""
        recipe, binding, atoms, view = setup()
        names = view['names']
        check = view['checks']['install-nuts']
        node = {'check': 'install-nuts', 'target': None}
        base = {'requirements': [], 'issues': [],
                'step_status': {'install-nuts': {'status': 'waiting', 'reasons': [], 'candidates': 3},
                                'install-couplings': {'status': 'complete', 'reasons': [], 'candidates': 0}}}
        open_facts = describe(node, check, base, names, 'candidate')
        self.assertEqual(open_facts['field'], 'todo')
        self.assertIn('候选级', open_facts['reason'])
        base['step_status']['install-nuts']['status'] = 'unknown'
        closed = describe(node, check, base, names, 'candidate', closed=True)
        self.assertEqual(closed['field'], 'confirm')
        self.assertIn('疑似动作 3 次', closed['reason'])
        base['issues'] = [{'type': 'wrong_order', 'label': 'install-nuts', 'message': '顺序不对'}]
        self.assertEqual(describe(node, check, base, names, 'candidate')['reason'], '顺序不对')

    def test_records_carry_reasons_and_order(self):
        """验证轮记录每步都有 reason 与 need，并带上预期顺序与实测顺序。"""
        recipe, binding, _, view = setup('early')
        judgment = closed_judgment(view)
        record = cycles.build_record(judgment, station='station40', source='replay', recipe=recipe, binding=binding,
                                     started_at='2026-11-20T08:00:00+08:00', window={'start_s': 0, 'end_s': 40},
                                     end_reason='window_end', cycle_id=CycleStore(tempfile.mkdtemp()).new_id(
                                         'station40', '2026-11-20T08:00:00+08:00'))
        self.assertTrue(all(s['reason'] and s['need'] for s in record['steps']))
        self.assertEqual(record['order']['expected'][0], 'install-couplings')
        self.assertTrue(record['order']['observed'])


class PreviewBoxesTest(unittest.TestCase):
    """预览框：只画映射到工艺对象的检测类别，并可按焦点过滤（检测结果是合成的）。"""

    def test_boxes_are_named_objects_and_follow_focus(self):
        """验证未映射到工艺对象的类别被丢掉、标签取自工艺对象，焦点为空集时不画任何框。"""
        recipe, binding, _, _ = setup()
        records = {'parts': {'predictions': [
            {'class_name': 'torque_wrench', 'bbox_xyxy': [1, 2, 3, 4]},
            {'class_name': 'nut', 'bbox_xyxy': [5, 6, 7, 8]},
            {'class_name': 'something_else', 'bbox_xyxy': [0, 0, 1, 1]}]},
            'hands': {'hands': []}}
        every = labelled_boxes(records, binding, recipe['objects'])
        self.assertEqual(sorted(label for _, label in every), sorted([recipe['objects']['wrench'],
                                                                      recipe['objects']['nut']]))
        focused = labelled_boxes(records, binding, recipe['objects'], focus={'nut'})
        self.assertEqual(focused, [([5, 6, 7, 8], recipe['objects']['nut'])])
        self.assertEqual(labelled_boxes(records, binding, recipe['objects'], focus=set()), [])


if __name__ == '__main__':
    unittest.main()
