"""作业段 → 检查项 → 内核判定的单元测试：轮次归属、标志零件、候选证据、只判能识别的工序。"""
import json
import unittest
from pathlib import Path

from edge.judging.kernel import compile_recipe, evaluate
from edge.recognition.work_steps import (assign_checks, marker_times, missing_spans, observations, scoped_recipe, subtract,
                                         unsure_spans)
from edge.records.view import observation_from_dict
from edge.tools.config import load_library

DATA = Path(__file__).parent / 'data/station40_20261219'
RECIPE, BINDING, CONFIG = (json.loads((DATA / f'{n}.json').read_text(encoding='utf-8'))
                           for n in ('recipe.draft', 'binding.draft', 'tool_actions.dev'))
STACKS = {'S1': 'stack-1', 'S2': 'stack-2', 'S3': 'stack-3'}


def seg(tool, stack, start, end):
    """一个作业段。"""
    return {'tool': tool, 'stack': stack, 'start_s': start, 'end_s': end}


def sweep(tool, start, stacks=('S1', 'S2', 'S3')):
    """同一工具依次做几摞，每摞 10 秒、间隔 2 秒。"""
    return [seg(tool, s, start + 12 * i, start + 12 * i + 10) for i, s in enumerate(stacks)]


FULL = (sweep('drill', 0) + sweep('wrench', 50) + sweep('wrench', 90) + sweep('wrench', 300)
        + sweep('wrench', 600) + sweep('paint', 700))


def judge(segments, markers, trusted=CONFIG['developmentTrust'], unsure=(), end=800, all_recognised=True):
    """走完整链路，返回内核结果；all_recognised=False 时保留“还有工序识别不了”的记录。"""
    recognised = {'pretighten-couplings', 'tighten-couplings', 'tighten-nuts', 'tighten-indicators', 'mark'}
    recipe, _ = scoped_recipe(RECIPE, recognised)
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
    if all_recognised:
        recipe = {**recipe, 'unrecognised': []}
    assigned = assign_checks(segments, CONFIG['checks'], markers)
    found = observations(assigned, checks, STACKS, 'station40', [(0, end)], unsure, trusted,
                         missing_spans(assigned, STACKS, (0, end), unsure))
    return evaluate(compile_recipe(recipe, BINDING, load_library()['atoms']),
                    [observation_from_dict(o) for o in found], 'station40', 0, end)


class AssignTests(unittest.TestCase):
    """扳手段归到哪个检查项。"""

    def checks(self, segments, markers=None):
        """按时间顺序的检查项列表。"""
        return [c for _, c, _ in assign_checks(segments, CONFIG['checks'], markers)]

    def test_second_pass_right_away_is_the_same_round(self):
        self.assertEqual(self.checks(sweep('drill', 0) + sweep('wrench', 50) + sweep('wrench', 90)),
                         ['pretighten-couplings'] * 3 + ['tighten-couplings'] * 6)

    def test_rounds_follow_the_process_and_indicator_round_needs_the_indicator(self):
        self.assertEqual(self.checks(FULL, {'indicator': 500})[3::3],
                         ['tighten-couplings', 'tighten-couplings', 'tighten-nuts', 'tighten-indicators', 'mark'])

    def test_skipped_nut_round_is_not_filled_by_the_indicator_round(self):
        got = self.checks(sweep('drill', 0) + sweep('wrench', 50) + sweep('wrench', 600), {'indicator': 500})
        self.assertNotIn('tighten-nuts', got)
        self.assertIn('tighten-indicators', got)

    def test_unclear_rounds_are_left_open(self):
        self.assertEqual(self.checks(sweep('wrench', 50)), [None] * 3)
        extra = sweep('drill', 0) + sweep('wrench', 50) + sweep('wrench', 300) + sweep('wrench', 600)
        self.assertEqual(self.checks(extra)[-3:], [None] * 3)

    def test_marker_must_stay_visible(self):
        self.assertIsNone(marker_times([1, 5, 9, 9.5]))
        self.assertEqual(marker_times([1, 5, 5.5, 6, 6.5, 7, 7.5, 8]), 5)

    def test_unseen_tool_only_matters_when_a_stack_lacks_evidence(self):
        unseen = [{'tool': 'wrench', 'start_s': 73, 'end_s': 80}]
        two = assign_checks(sweep('drill', 0) + sweep('wrench', 50, ('S1', 'S2')), CONFIG['checks'])
        self.assertEqual([u[:3] for u in unsure_spans(unseen, two, STACKS)], [(73, 80, 'tighten-couplings')])
        three = assign_checks(sweep('drill', 0) + sweep('wrench', 50), CONFIG['checks'])
        self.assertEqual(unsure_spans(unseen, three, STACKS), [])
        self.assertEqual(unsure_spans([{'tool': 'wrench', 'start_s': 400, 'end_s': 405}], two, STACKS), [])

    def test_missing_spans_wait_until_the_round_is_over(self):
        two = assign_checks(sweep('drill', 0, ('S1', 'S2')), CONFIG['checks'])
        self.assertEqual(missing_spans(two, STACKS, (0, None)), [])        # 第三摞可能还没轮到
        self.assertEqual([m[:4] for m in missing_spans(two, STACKS, (0, 40))],
                         [(10, 12, 'pretighten-couplings', 'stack-3'), (22, 40, 'pretighten-couplings', 'stack-3')])
        later = assign_checks(sweep('drill', 0, ('S1', 'S2')) + sweep('wrench', 50), CONFIG['checks'])
        self.assertEqual([m[:2] for m in missing_spans(later, STACKS, (0, None))], [(10, 12), (22, 50)])

    def test_missing_spans_stay_near_the_round_and_skip_doubted_steps(self):
        two = assign_checks(sweep('drill', 200, ('S1', 'S2')), CONFIG['checks'])
        spans = missing_spans(two, STACKS, (0, 900))
        self.assertEqual((spans[0][0], spans[-1][1]), (140, 282))          # 前后各 60 秒
        self.assertEqual(missing_spans(two, STACKS, (0, 900), [(225, 230, 'pretighten-couplings', '')]), [])

    def test_subtract(self):
        self.assertEqual(subtract((0, 10), [(2, 3), (3, 5), (9, 12)]), [(0, 2), (5, 9)])


class JudgeTests(unittest.TestCase):
    """接上内核后的整批结论。"""

    def test_full_batch_passes_and_extra_pass_is_fine(self):
        result = judge(FULL, {'indicator': 500})
        self.assertEqual((result['status'], result['issues'], result['uncertain_intervals']), ('PASS', [], []))

    def test_unrecognised_steps_keep_a_clean_batch_from_passing(self):
        result = judge(FULL, {'indicator': 500}, all_recognised=False)
        self.assertEqual((result['status'], result['issues'], result['all_required_completed']), ('INDETERMINATE', [], True))
        self.assertIn('装螺母', result['uncertain_intervals'][0]['reason'])

    def test_unrecognised_steps_do_not_hide_a_real_failure(self):
        no_nuts = [s for s in FULL if not 300 <= s['start_s'] < 400]
        self.assertEqual(judge(no_nuts, {'indicator': 500}, all_recognised=False)['status'], 'FAIL')

    def test_missed_stack_goes_to_review_and_is_named(self):
        for stack, start in (('S1', 300), ('S2', 312), ('S3', 324)):
            result = judge([s for s in FULL if s['start_s'] != start], {'indicator': 500})
            done = {r['label']: r['observed_targets'] for r in result['requirements']}
            self.assertEqual(result['status'], 'INDETERMINATE')
            self.assertEqual(done['tighten-nuts'], [t for s, t in STACKS.items() if s != stack])
            self.assertFalse([i for i in result['issues'] if i['type'] == 'wrong_order'])   # 后面的工序不连带报顺序错
            self.assertTrue(any('没认出工具' in u['reason'] for u in result['uncertain_intervals']))

    def test_missed_stack_fails_when_there_was_no_time_for_it(self):
        tight = ([seg('drill', s, 10 * i, 10 * i + 9) for i, s in enumerate(STACKS)]
                 + [seg('wrench', 'S1', 30, 39), seg('wrench', 'S2', 40, 49)] + sweep('paint', 50))
        self.assertEqual(judge(tight, {}, end=90)['status'], 'FAIL')

    def test_step_missing_on_every_stack_still_fails(self):
        self.assertEqual(judge([s for s in FULL if s['tool'] != 'paint'], {'indicator': 500})['status'], 'FAIL')

    def test_unsure_span_turns_missing_into_review(self):
        segments = [s for s in FULL if not (s['stack'] == 'S3' and s['start_s'] == 324)]
        result = judge(segments, {'indicator': 500}, unsure=[(322, 336, 'tighten-nuts', '扳手被挡住')])
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertIn('扳手被挡住', [u['reason'] for u in result['uncertain_intervals']])

    def test_wrong_order_is_reported(self):
        early = [seg('paint', 'S1', 40, 48)]
        rest = [s for s in FULL if not (s['tool'] == 'paint' and s['stack'] == 'S1')]
        result = judge(early + rest, {'indicator': 500})
        self.assertIn('wrong_order', [i['type'] for i in result['issues']])

    def test_without_trust_nothing_counts_as_done(self):
        result = judge(FULL, {'indicator': 500}, trusted=())
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertFalse(any(r['completed'] for r in result['requirements']))


class ScopeTests(unittest.TestCase):
    """去掉不能识别的工序。"""

    def test_prerequisites_are_relinked(self):
        recipe, skipped = scoped_recipe(RECIPE, {'tighten-couplings', 'tighten-nuts', 'mark'})
        requires = {c['id']: c['requires'] for card in recipe['cards'] for c in card['checks']}
        self.assertEqual(requires, {
            'tighten-couplings': [], 'tighten-nuts': [{'from': ['tighten-couplings'], 'scope': 'same_target'}],
            'mark': [{'from': ['tighten-nuts'], 'scope': 'same_target'}]})
        self.assertEqual(len(skipped), 5)
        self.assertEqual(len(recipe['unrecognised']), 5)
        self.assertEqual(scoped_recipe(recipe, {'mark'})[0]['unrecognised'][:5], recipe['unrecognised'])   # 再裁一次也不丢


if __name__ == '__main__':
    unittest.main()
