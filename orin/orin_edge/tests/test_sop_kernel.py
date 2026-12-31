"""内核回归：2026-10-16 审计中发现的缺陷（合成事件流，不代表录像上的识别精度）。

事件与计划都是这里手工构造的合成输入，不是真实录像或真实相机的输出。
边界：只验证内核的判定、问题清单与 next_steps；看板呈现与合规统计在 PC／看板侧，不在本文件。
"""
import unittest

from edge.judging.kernel import Observation, Plan, Prerequisite, Step, evaluate, validate_plan


def legacy_plan(max_gap=None):
    """把 2026-10-16 审计场景写成计划：两圈检查、紧固与标记各覆盖 A／B。

    圈数 2 与目标 A／B 都来自该审计场景，是合成输入；max_gap 用来构造不同的间隙容忍参数。
    """
    return Plan(name='合成两圈与标记', steps=(
        Step(1, '检查两圈', 'label:1', required_units=2, requires_completion=True, label=1),
        Step(2, '紧固', 'label:2', targets=('A', 'B'), coverage_targets=('A', 'B'), requires_completion=True, label=2),
        Step(3, '标记', 'label:3', targets=('A', 'B'), coverage_targets=('A', 'B'), requires_completion=True,
             prerequisites=(Prerequisite((2,), 'same_target'),), label=3)),
        order_mode='dependencies', allow_repeats=True, max_tolerated_gap_s=max_gap, strict_vocabulary=True,
        has_requirements=True)


def obs(start, end, label, target=None, units=None, completed=True, provider='manual', source='v', trusted=True):
    """构造一条观察；label 为 None 表示有观察但没有动作（idle），provider 同时作为 status。"""
    return Observation(source, start, end, None if label is None else f'label:{label}', target=target,
                       trusted=trusted, completed=completed, units=units, provider=provider, status=provider)


def full_run():
    """一条把两圈、紧固与标记都做完的完整事件流（合成）。"""
    return [obs(0, 1, 1, units=2), obs(1, 2, 2, 'A'), obs(2, 3, 2, 'B'), obs(3, 4, 3, 'A'), obs(4, 5, 3, 'B')]


class KernelTests(unittest.TestCase):
    """内核在这份两圈计划上的判定：完成、顺序、来源合并、数量、待复核与未观测时段。"""

    def setUp(self):
        self.plan = legacy_plan()

    def run_plan(self, observations, end=5, plan=None, closed=True):
        return evaluate(plan or self.plan, observations, 'v', 0, end, closed)

    def test_full_run_passes(self):
        """验证整条合成事件流按依赖顺序做完后判 PASS。"""
        self.assertEqual(self.run_plan(full_run())['status'], 'PASS')

    def test_next_steps_follow_prerequisites_per_target(self):
        """验证 next_steps 按目标给出前置未满足的工步：空输入先要两圈，紧固 A 后 A 可标记而 B 仍要等。"""
        result = self.run_plan([], closed=False)
        self.assertEqual([(n['label'], n['targets']) for n in result['next_steps']], [(1, []), (2, ['A', 'B'])],
                         'marking needs a tightened target first')
        result = self.run_plan(full_run()[:2], closed=False)
        self.assertEqual([(n['label'], n['targets']) for n in result['next_steps']], [(2, ['B']), (3, ['A'])],
                         'A is tightened: A may be marked, B still needs tightening')
        self.assertEqual(self.run_plan(full_run())['next_steps'], [], 'nothing left')

    def test_repeated_wrong_order_attempts_are_one_issue(self):
        """验证同一目标上连续三次提前标记只算一条 wrong_order（计数 3、起止覆盖这三段），判定仍为 FAIL；
        换成不同目标则分开计数。"""
        idle = lambda a, b: obs(a, b, None)  # noqa: E731  （观测到但什么都没做：不算未观测间隙）
        early = [idle(0, .1), obs(.1, .2, 3, 'A'), idle(.2, .3), obs(.3, .4, 3, 'A'), idle(.4, .5), obs(.5, .6, 3, 'A'), idle(.6, .7)]
        result = self.run_plan(early + [obs(0.7, 1, 1, units=2)], end=1)
        wrong = [i for i in result['issues'] if i['type'] == 'wrong_order']
        self.assertEqual(len(wrong), 1)
        self.assertEqual((wrong[0]['count'], wrong[0]['start_s'], wrong[0]['end_s']), (3, 0.1, 0.6))
        self.assertEqual(result['status'], 'FAIL', 'the verdict does not change')
        other = self.run_plan([idle(0, .1), obs(.1, .2, 3, 'A'), idle(.2, .3), obs(.3, .4, 3, 'B'), idle(.4, .7),
                               obs(0.7, 1, 1, units=2)], end=1)
        self.assertEqual(len([i for i in other['issues'] if i['type'] == 'wrong_order']), 2, 'different targets stay apart')

    def test_same_lap_reported_by_two_sources_is_one_occurrence(self):
        """验证两个来源在同一时段报的同一次动作只算一次出现，数量不相加，因此要 2 圈时仍判未完成。"""
        events = [obs(0, 1, 1, units=1), obs(0.2, 0.9, 1, units=1, provider='rule')] + full_run()[1:]
        result = self.run_plan(events)
        self.assertFalse(result['requirements'][0]['completed'])
        self.assertEqual(len([t for t in result['timeline'] if t['label'] == 1]), 1)
        self.assertEqual(result['timeline'][0]['providers'], ['manual', 'rule'])

    def test_cumulative_count_comes_from_one_observation(self):
        """验证累计数量只认单次观察里明确给出的数：拆成两条各 1 的观察凑不成 2。"""
        result = self.run_plan(full_run())
        self.assertEqual(result['requirements'][0]['observed_units'], 2)
        split = [obs(0, .5, 1, units=1), obs(.5, 1, 1, units=1)] + full_run()[1:]
        self.assertFalse(self.run_plan(split)['requirements'][0]['completed'])

    def test_conflicting_sources_need_review(self):
        """验证同一位置出现"完成"与"未完成"两种来源时判 INDETERMINATE，并把不一致的时段列进不确定区间。"""
        events = full_run() + [obs(3.1, 3.9, 3, 'A', completed=False, provider='rule')]
        result = self.run_plan(events)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertTrue(any('不一致' in u['reason'] for u in result['uncertain_intervals']))

    def test_unobserved_step_is_unknown_not_missing(self):
        """验证没观测到不等于没做：少一个目标为 partial，完全没标记为 unknown，补上 idle 证据才判 missing。"""
        events = [e for e in full_run() if not (e.action == 'label:3' and e.target == 'B')]
        result = self.run_plan(events)
        self.assertEqual(result['step_status'][3]['status'], 'partial')
        no_marks = [e for e in full_run() if e.action != 'label:3']
        self.assertEqual(self.run_plan(no_marks)['step_status'][3]['status'], 'unknown')
        idle = no_marks + [Observation('v', 3, 5, None, idle=True, status='manual')]
        self.assertEqual(self.run_plan(idle)['step_status'][3]['status'], 'missing')

    def test_open_run_waits_instead_of_missing(self):
        """验证轮还没闭合（closed=False）时结果给 RUNNING，缺的工步状态是 waiting 而不是 missing。"""
        result = self.run_plan(full_run()[:2], closed=False)
        self.assertEqual(result['status'], 'RUNNING')
        self.assertEqual(result['step_status'][3]['status'], 'waiting')

    def test_other_source_and_outside_window_are_not_evidence(self):
        """验证别的相机来源与轮窗口之外的事件都不作证据，判定日志里分别记 rejected 与 outside。"""
        events = full_run()
        events[0] = obs(0, 1, 1, units=2, source='other-camera')
        events.append(obs(50, 51, 3, 'B'))
        result = self.run_plan(events)
        self.assertFalse(result['requirements'][0]['completed'])
        decisions = {(e['start_s'], e['decision']) for e in result['log']}
        self.assertIn((0, 'rejected'), decisions)
        self.assertIn((50, 'outside'), decisions)

    def test_candidate_never_completes(self):
        """验证候选级证据（trusted=False）能进日志但不会让工步完成，结果转为待复核。"""
        events = full_run()[:4] + [obs(4, 5, 3, 'B', trusted=False, provider='predicted')]
        result = self.run_plan(events)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertFalse(result['requirements'][2]['completed'])

    def test_short_gap_with_step_candidate_is_never_tolerated(self):
        """验证间隙里带工步候选证据时不按 max_gap 容忍（判 INDETERMINATE）；纯未覆盖间隙才容忍并记原因。"""
        plan = legacy_plan(max_gap=1)
        events = full_run()[:4] + [obs(4, 4.3, 3, 'B', trusted=False, provider='predicted'), obs(4.3, 5, 3, 'B')]
        self.assertEqual(self.run_plan(events, plan=plan)['status'], 'INDETERMINATE')
        gap = full_run()[:4] + [obs(4.3, 5, 3, 'B')]
        result = self.run_plan(gap, plan=plan)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['tolerated_gaps'][0]['reason'], '未覆盖的时间段')

    def test_prerequisite_possibly_in_unobserved_time_is_not_order_error(self):
        """验证前置可能落在未观测时段时不算顺序异常（判 INDETERMINATE）；有 idle 证据证明没做才算 wrong_order。"""
        no_tighten_b = [e for e in full_run() if not (e.action == 'label:2' and e.target == 'B')]
        gap = self.run_plan(no_tighten_b)
        self.assertNotIn('wrong_order', [i['type'] for i in gap['issues']])
        self.assertEqual(gap['status'], 'INDETERMINATE')
        observed = no_tighten_b + [Observation('v', 2, 3, None, idle=True)]
        self.assertIn('wrong_order', [i['type'] for i in self.run_plan(observed)['issues']])
        mid_cycle = evaluate(self.plan, observed, 'v', 0, 5, cycle_start_observed=False)
        self.assertNotIn('wrong_order', [i['type'] for i in mid_cycle['issues']])

    def test_ambiguous_instances_are_rejected_at_validation(self):
        """验证两个工步的目标覆盖有重叠时，在 validate_plan 阶段就报出"目标重叠"。"""
        plan = Plan('x', (Step('a', 'a', 'mark', 'pen', ('A',), ('A',)), Step('b', 'b', 'mark', 'pen', ('A', 'B'), ('A', 'B'))))
        self.assertTrue(any('目标重叠' in e for e in validate_plan(plan)))

    def test_required_measurement_must_be_verified_and_match(self):
        """验证要求度量值的工步：没有人工核验时转待复核，值吻合才 PASS，值不符报 measurement_mismatch。"""
        step = Step('t', '紧固', 'tighten', 'tool', ('A',), ('A',), requires_completion=True,
                    measurement={'value': 45, 'unit': 'N·m', 'required_for_completion': True})
        plan = Plan('x', (step,))
        base = Observation('v', 0, 1, 'tighten', 'tool', 'A', completed=True)
        self.assertEqual(evaluate(plan, [base], 'v', 0, 1)['status'], 'INDETERMINATE')
        ok = Observation('v', 0, 1, 'tighten', 'tool', 'A', completed=True,
                         measurement={'verification': 'manual', 'value': 45})
        self.assertEqual(evaluate(plan, [ok], 'v', 0, 1)['status'], 'PASS')
        wrong = Observation('v', 0, 1, 'tighten', 'tool', 'A', completed=True,
                            measurement={'verification': 'device', 'value': 30})
        self.assertIn('measurement_mismatch', [i['type'] for i in evaluate(plan, [wrong], 'v', 0, 1)['issues']])

    def test_prerequisite_with_several_parents_maps_each_target(self):
        """验证同位置前置有多个父工步时按目标一一对应：B 没安装就先标记 B，只报 B 的顺序问题。"""
        steps = (Step('ia', 'i', 'install', 'a', ('A',), ('A',), requires_completion=True),
                 Step('ib', 'i', 'install', 'b', ('B',), ('B',), requires_completion=True),
                 Step('m', 'm', 'mark', 'pen', ('A', 'B'), ('A', 'B'), requires_completion=True,
                      prerequisites=(Prerequisite(('ia', 'ib'), 'same_target'),)))
        plan = Plan('x', steps)
        events = [Observation('v', 0, 1, 'install', 'a', 'A', completed=True),
                  Observation('v', 1, 2, 'mark', 'pen', 'A', completed=True),
                  Observation('v', 2, 3, 'mark', 'pen', 'B', completed=True),
                  Observation('v', 3, 4, 'install', 'b', 'B', completed=True)]
        result = evaluate(plan, events, 'v', 0, 4)
        self.assertEqual([i['target_id'] for i in result['issues'] if i['type'] == 'wrong_order'], ['B'])



class TargetOptionTests(unittest.TestCase):
    """证据知道目标的类别（例如扳手头类型）但不知道是哪一个实例时的归属规则。"""

    def setUp(self):
        self.plan = Plan(name='紧固', steps=(
            Step('couplings', '紧固接头', 'tighten', 'fastener', targets=('A', 'B'), coverage_targets=('A', 'B'),
                 requires_completion=True, infer_single_target=True),
            Step('indicator', '紧固指示器', 'tighten', 'fastener', targets=('I',), coverage_targets=('I',),
                 requires_completion=True, infer_single_target=True)))

    def tighten(self, start, options=(), target=None, trusted=True):
        """构造一条紧固观察（合成）；options 为候选目标列表，给不出唯一位置时用它表达"知道类型"。"""
        return Observation('v', start, start + 1, 'tighten', 'fastener', target=target, trusted=trusted,
                           completed=True, target_options=options, id=f'o{start}')

    def test_single_option_resolves_the_target(self):
        """验证候选只留一个目标时直接归到该实例，指示器工步因此完成。"""
        result = evaluate(self.plan, [self.tighten(0, ('I',))], 'v', 0, 2)
        self.assertEqual(result['step_status']['indicator']['status'], 'complete')

    def test_options_pick_the_instance_but_never_fill_coverage(self):
        """验证两个候选只用来选实例、不填覆盖：接头工步转复核，指示器仍是 missing，日志都归到接头工步。"""
        result = evaluate(self.plan, [self.tighten(0, ('A', 'B')), self.tighten(1, ('A', 'B'))], 'v', 0, 2)
        self.assertEqual(result['step_status']['couplings']['status'], 'review')
        self.assertEqual(result['requirements'][0]['observed_targets'], [])
        self.assertEqual(result['step_status']['indicator']['status'], 'missing')
        self.assertTrue(all(e['step'] == 'couplings' for e in result['log']))

    def test_without_options_two_instances_stay_ambiguous(self):
        """验证没有位置信息、又有两个实例可选时无法归属，给出"缺少物理位置"的原因。"""
        result = evaluate(self.plan, [self.tighten(0)], 'v', 0, 2)
        self.assertIn('缺少物理位置，无法确定属于哪个实例', result['step_status']['couplings']['reasons'])

    def test_candidates_are_attributed_but_never_complete(self):
        """验证候选证据能归到对应工步并计入候选数，但工步不会变成 complete。"""
        result = evaluate(self.plan, [self.tighten(0, ('I',), trusted=False)], 'v', 0, 2)
        self.assertEqual(result['log'][0]['decision'], 'candidate')
        self.assertEqual(result['log'][0]['step'], 'indicator')
        self.assertEqual(result['step_status']['indicator']['candidates'], 1)
        self.assertNotEqual(result['step_status']['indicator']['status'], 'complete')


class SameTargetValidationTests(unittest.TestCase):
    """同位置前置的配置校验：前置本身没有覆盖目标时应在配置阶段被拒。"""

    def test_same_target_parent_without_shared_targets_is_refused(self):
        """验证把次数类工步当作同位置前置时 validate_plan 报"前置会被忽略"，避免判定阶段被静默跳过。"""
        # 次数类工步没有覆盖目标，若当同位置前置，判定时会被跳过。
        steps = (Step('dip', '蘸漆', 'dip', required_units=1, requires_completion=True),
                 Step('mark', '标记', 'mark', targets=('A', 'B'), coverage_targets=('A', 'B'), requires_completion=True,
                      prerequisites=(Prerequisite(('dip',), 'same_target'),)))
        errors = validate_plan(Plan(name='x', steps=steps))
        self.assertTrue(any('前置会被忽略' in e for e in errors), errors)

if __name__ == '__main__':
    unittest.main()
