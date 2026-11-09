"""Kernel regressions for defects found in the 2026-10-16 audit (synthetic, not video accuracy)."""
import unittest

from sop_kernel import Observation, Plan, Prerequisite, Step, compile_legacy, evaluate, validate_plan

CONFIG = {
    'name': '合成两圈与标记', 'order_mode': 'dependencies', 'allow_repeats': True,
    'labels': {'0': '空闲', '1': '检查两圈', '2': '紧固', '3': '标记'},
    'steps': [
        {'label': 1, 'requires_completion': True, 'required_units': 2},
        {'label': 2, 'requires_completion': True, 'required_targets': ['A', 'B']},
        {'label': 3, 'requires_completion': True, 'required_targets': ['A', 'B'],
         'prerequisites': [{'label': 2, 'scope': 'same_target'}]},
    ],
}


def obs(start, end, label, target=None, units=None, completed=True, provider='manual', source='v', trusted=True):
    return Observation(source, start, end, None if label is None else f'label:{label}', target=target,
                       trusted=trusted, completed=completed, units=units, provider=provider, status=provider)


def full_run():
    return [obs(0, 1, 1, units=2), obs(1, 2, 2, 'A'), obs(2, 3, 2, 'B'), obs(3, 4, 3, 'A'), obs(4, 5, 3, 'B')]


class KernelTests(unittest.TestCase):
    def setUp(self):
        self.plan = compile_legacy(CONFIG)

    def run_plan(self, observations, end=5, plan=None, closed=True):
        return evaluate(plan or self.plan, observations, 'v', 0, end, closed)

    def test_full_run_passes(self):
        self.assertEqual(self.run_plan(full_run())['status'], 'PASS')

    def test_next_steps_follow_prerequisites_per_target(self):
        result = self.run_plan([], closed=False)
        self.assertEqual([(n['label'], n['targets']) for n in result['next_steps']], [(1, []), (2, ['A', 'B'])],
                         'marking needs a tightened target first')
        result = self.run_plan(full_run()[:2], closed=False)
        self.assertEqual([(n['label'], n['targets']) for n in result['next_steps']], [(2, ['B']), (3, ['A'])],
                         'A is tightened: A may be marked, B still needs tightening')
        self.assertEqual(self.run_plan(full_run())['next_steps'], [], 'nothing left')

    def test_repeated_wrong_order_attempts_are_one_issue(self):
        idle = lambda a, b: obs(a, b, None)  # noqa: E731  (watched, nothing done: no unobserved gap)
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
        events = [obs(0, 1, 1, units=1), obs(0.2, 0.9, 1, units=1, provider='rule')] + full_run()[1:]
        result = self.run_plan(events)
        self.assertFalse(result['requirements'][0]['completed'])
        self.assertEqual(len([t for t in result['timeline'] if t['label'] == 1]), 1)
        self.assertEqual(result['timeline'][0]['providers'], ['manual', 'rule'])

    def test_cumulative_count_comes_from_one_observation(self):
        result = self.run_plan(full_run())
        self.assertEqual(result['requirements'][0]['observed_units'], 2)
        split = [obs(0, .5, 1, units=1), obs(.5, 1, 1, units=1)] + full_run()[1:]
        self.assertFalse(self.run_plan(split)['requirements'][0]['completed'])

    def test_conflicting_sources_need_review(self):
        events = full_run() + [obs(3.1, 3.9, 3, 'A', completed=False, provider='rule')]
        result = self.run_plan(events)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertTrue(any('不一致' in u['reason'] for u in result['uncertain_intervals']))

    def test_unobserved_step_is_unknown_not_missing(self):
        events = [e for e in full_run() if not (e.action == 'label:3' and e.target == 'B')]
        result = self.run_plan(events)
        self.assertEqual(result['step_status'][3]['status'], 'partial')
        no_marks = [e for e in full_run() if e.action != 'label:3']
        self.assertEqual(self.run_plan(no_marks)['step_status'][3]['status'], 'unknown')
        idle = no_marks + [Observation('v', 3, 5, None, idle=True, status='manual')]
        self.assertEqual(self.run_plan(idle)['step_status'][3]['status'], 'missing')

    def test_open_run_waits_instead_of_missing(self):
        result = self.run_plan(full_run()[:2], closed=False)
        self.assertEqual(result['status'], 'RUNNING')
        self.assertEqual(result['step_status'][3]['status'], 'waiting')

    def test_other_source_and_outside_window_are_not_evidence(self):
        events = full_run()
        events[0] = obs(0, 1, 1, units=2, source='other-camera')
        events.append(obs(50, 51, 3, 'B'))
        result = self.run_plan(events)
        self.assertFalse(result['requirements'][0]['completed'])
        decisions = {(e['start_s'], e['decision']) for e in result['log']}
        self.assertIn((0, 'rejected'), decisions)
        self.assertIn((50, 'outside'), decisions)

    def test_candidate_never_completes(self):
        events = full_run()[:4] + [obs(4, 5, 3, 'B', trusted=False, provider='predicted')]
        result = self.run_plan(events)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertFalse(result['requirements'][2]['completed'])

    def test_short_gap_with_step_candidate_is_never_tolerated(self):
        plan = compile_legacy({**CONFIG, 'max_tolerated_gap_s': 1})
        events = full_run()[:4] + [obs(4, 4.3, 3, 'B', trusted=False, provider='predicted'), obs(4.3, 5, 3, 'B')]
        self.assertEqual(self.run_plan(events, plan=plan)['status'], 'INDETERMINATE')
        gap = full_run()[:4] + [obs(4.3, 5, 3, 'B')]
        result = self.run_plan(gap, plan=plan)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['tolerated_gaps'][0]['reason'], '未覆盖的时间段')

    def test_prerequisite_possibly_in_unobserved_time_is_not_order_error(self):
        no_tighten_b = [e for e in full_run() if not (e.action == 'label:2' and e.target == 'B')]
        gap = self.run_plan(no_tighten_b)
        self.assertNotIn('wrong_order', [i['type'] for i in gap['issues']])
        self.assertEqual(gap['status'], 'INDETERMINATE')
        observed = no_tighten_b + [Observation('v', 2, 3, None, idle=True)]
        self.assertIn('wrong_order', [i['type'] for i in self.run_plan(observed)['issues']])
        mid_cycle = evaluate(self.plan, observed, 'v', 0, 5, cycle_start_observed=False)
        self.assertNotIn('wrong_order', [i['type'] for i in mid_cycle['issues']])

    def test_ambiguous_instances_are_rejected_at_validation(self):
        plan = Plan('x', (Step('a', 'a', 'mark', 'pen', ('A',), ('A',)), Step('b', 'b', 'mark', 'pen', ('A', 'B'), ('A', 'B'))))
        self.assertTrue(any('目标重叠' in e for e in validate_plan(plan)))

    def test_required_measurement_must_be_verified_and_match(self):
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
    """Evidence that knows the kind of target (e.g. from the wrench-head type) but not which one."""

    def setUp(self):
        self.plan = Plan(name='紧固', steps=(
            Step('couplings', '紧固接头', 'tighten', 'fastener', targets=('A', 'B'), coverage_targets=('A', 'B'),
                 requires_completion=True, infer_single_target=True),
            Step('indicator', '紧固指示器', 'tighten', 'fastener', targets=('I',), coverage_targets=('I',),
                 requires_completion=True, infer_single_target=True)))

    def tighten(self, start, options=(), target=None, trusted=True):
        return Observation('v', start, start + 1, 'tighten', 'fastener', target=target, trusted=trusted,
                           completed=True, target_options=options, id=f'o{start}')

    def test_single_option_resolves_the_target(self):
        result = evaluate(self.plan, [self.tighten(0, ('I',))], 'v', 0, 2)
        self.assertEqual(result['step_status']['indicator']['status'], 'complete')

    def test_options_pick_the_instance_but_never_fill_coverage(self):
        result = evaluate(self.plan, [self.tighten(0, ('A', 'B')), self.tighten(1, ('A', 'B'))], 'v', 0, 2)
        self.assertEqual(result['step_status']['couplings']['status'], 'review')
        self.assertEqual(result['requirements'][0]['observed_targets'], [])
        self.assertEqual(result['step_status']['indicator']['status'], 'missing')
        self.assertTrue(all(e['step'] == 'couplings' for e in result['log']))

    def test_without_options_two_instances_stay_ambiguous(self):
        result = evaluate(self.plan, [self.tighten(0)], 'v', 0, 2)
        self.assertIn('缺少物理位置，无法确定属于哪个实例', result['step_status']['couplings']['reasons'])

    def test_candidates_are_attributed_but_never_complete(self):
        result = evaluate(self.plan, [self.tighten(0, ('I',), trusted=False)], 'v', 0, 2)
        self.assertEqual(result['log'][0]['decision'], 'candidate')
        self.assertEqual(result['log'][0]['step'], 'indicator')
        self.assertEqual(result['step_status']['indicator']['candidates'], 1)
        self.assertNotEqual(result['step_status']['indicator']['status'], 'complete')


class SameTargetValidationTests(unittest.TestCase):
    def test_same_target_parent_without_shared_targets_is_refused(self):
        # A count step (no coverage targets) as a same-position parent would be skipped at judgment time.
        steps = (Step('dip', '蘸漆', 'dip', required_units=1, requires_completion=True),
                 Step('mark', '标记', 'mark', targets=('A', 'B'), coverage_targets=('A', 'B'), requires_completion=True,
                      prerequisites=(Prerequisite(('dip',), 'same_target'),)))
        errors = validate_plan(Plan(name='x', steps=steps))
        self.assertTrue(any('前置会被忽略' in e for e in errors), errors)

if __name__ == '__main__':
    unittest.main()
