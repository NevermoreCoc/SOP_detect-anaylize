"""整批识别与按批切分的单元测试：合成检测框，不加载模型、不读录像。"""
import json
import unittest
from pathlib import Path

from edge.recognition.batch_actions import (BatchObserver, BatchRun, config_errors, recognise, stack_targets,
                                            watched_spans)
from edge.recognition.work_steps import scoped_recipe
from edge.records.cycles import steps_of
from edge.runtime.tracker import CycleTracker, recognition_observer
from edge.tools.config import load_library
from edge.tools.settings import SETTINGS

DATA = Path(__file__).parent / 'data/station40_20261219'
CONFIG = {**json.loads((DATA / 'tool_actions.dev.json').read_text(encoding='utf-8')), 'model': 'parts'}
CHECKS = {'pretighten-couplings', 'mark'}
CONFIG['checks'] = {'drill': 'pretighten-couplings', 'paint': 'mark'}
PARTIAL = scoped_recipe(json.loads((DATA / 'recipe.draft.json').read_text(encoding='utf-8')), CHECKS)[0]
RECIPE = {**PARTIAL, 'unrecognised': []}      # 当作全部工序都能识别；PARTIAL 保留“还有工序识别不了”
BINDING = {**json.loads((DATA / 'binding.draft.json').read_text(encoding='utf-8')), 'toolActions': CONFIG,
           'models': {'parts': {'kind': 'detector'}}, 'objects': {
               'tank': {'model': 'parts', 'classes': ['tank']}, 'drill': {'model': 'parts', 'classes': ['shou_zuan']},
               'can': {'model': 'parts', 'classes': ['red_paint_can']}}}
BOXES = [[380, 0, 720, 400], [420, 420, 660, 740], [480, 750, 660, 920]]


def frame(t, drill=(), paint=(), empty=()):
    """时刻 t 的检测；drill / paint: [(摞序号, 起, 止)]；empty: [(起, 止)] 台面看不到油箱。"""
    if any(a <= t < b for a, b in empty):
        return []
    out = [('tank', 0.9, b) for b in BOXES]
    for name, plan in (('shou_zuan', drill), ('red_paint_can', paint)):
        for i, a, b in plan:
            if a <= t < b:
                x, y = BOXES[i][2] + 10 + 30 * (int(t * 2) % 2), (BOXES[i][1] + BOXES[i][3]) / 2
                out.append((name, 0.9, [x, y, x + 60, y + 40]))
    return out


DRILL = [(i, 10 + 15 * i, 20 + 15 * i) for i in range(3)]
PAINT = [(i, 80 + 20 * i, 95 + 20 * i) for i in range(3)]


def frames(end, **plan):
    """每 0.5 秒一帧。"""
    return [(k / 2, frame(k / 2, **plan)) for k in range(int(end * 2))]


def run_of(plan_frames):
    """喂完一段画面的识别状态。"""
    run = BatchRun(CONFIG)
    run.feed(plan_frames)
    return run


def record(detections):
    """检测列表 → 画面事实记录（与 facts/extract.py 同格式）。"""
    return {'predictions': [{'class_name': n, 'confidence': c, 'bbox_xyxy': b} for n, c, b in detections]}


def play(plan_frames, recipe=RECIPE):
    """逐帧喂给 CycleTracker，返回 (事件, 已结束的轮, tracker)。"""
    observe = recognition_observer(recipe, BINDING, 'station40', (1224, 1024), tuple(CHECKS))
    tracker = CycleTracker(recipe, BINDING, load_library()['atoms'], 'station40',
                           {'mode': 'kernel_complete', 'idleTimeoutS': 20}, observe, settings=SETTINGS)
    events, closed = [], []
    for t, detections in plan_frames:
        tracker.add(t, {'parts': record(detections)})
        if t == int(t):
            got, done = tracker.step(t)
            events += got
            closed += [done] if done else []
    return events, closed, tracker


class RecogniseTests(unittest.TestCase):
    """整批识别。"""

    def test_ongoing_work_is_open_and_not_finished(self):
        run = run_of(frames(18, drill=DRILL))
        self.assertEqual([s['open'] for s in run.segments(final=False)], [True])
        checks = {c['id']: c for card in RECIPE['cards'] for c in card['checks']}
        got = recognise(run, checks, 's', CHECKS, final=False)['observations']
        self.assertGreater([o for o in got if o['action']][0]['end_s'], 17.5)

    def test_partial_and_final_agree_once_work_is_over(self):
        spans = [[(s['start_s'], s['end_s']) for s in run_of(frames(75, drill=DRILL)).segments(final)]
                 for final in (True, False)]
        self.assertEqual(spans[0], spans[1])
        self.assertEqual(len(spans[0]), 3)

    def test_feeding_bit_by_bit_equals_all_at_once(self):
        checks = {c['id']: c for card in RECIPE['cards'] for c in card['checks']}
        plan, slow = frames(170, drill=DRILL, paint=PAINT, empty=[(160, 999)]), BatchRun(CONFIG)
        for k in range(0, len(plan), 7):
            slow.feed(plan[k:k + 7])
            recognise(slow, checks, 's', CHECKS, final=False)
        self.assertEqual(recognise(slow, checks, 's', CHECKS), recognise(run_of(plan), checks, 's', CHECKS))

    def test_table_out_of_sight_is_not_watched(self):
        history = run_of(frames(30, empty=[(10, 16)])).history
        self.assertEqual([round(a) for a, _ in watched_spans(history)], [1, 16])

    def test_config_must_match_recipe(self):
        self.assertEqual(config_errors(CONFIG, RECIPE, BINDING), [])
        bad = {**CONFIG, 'model': 'x', 'checks': {'drill': 'nope'}, 'targets': ['stack-9']}
        self.assertEqual(len(config_errors(bad, RECIPE, BINDING)), 3)
        with self.assertRaises(ValueError):
            BatchObserver(RECIPE, {**BINDING, 'toolActions': bad}, 'station40')


class BatchCycleTests(unittest.TestCase):
    """按批切分的轮。"""

    def test_cycle_runs_from_arrival_to_removal(self):
        events, closed, tracker = play(frames(200, drill=DRILL, paint=PAINT, empty=[(160, 999)]))
        self.assertEqual([(c['start'], c['reason']) for c in closed], [(0, 'batch_end')])
        self.assertAlmostEqual(closed[0]['end'], 159.5)      # 做完后不提前结束，搬走才算
        self.assertEqual(closed[0]['judgment']['status'], 'PASS')
        self.assertEqual([e['check'] for e in events if e['type'] == 'step_done'], ['pretighten-couplings'] * 3 + ['mark'] * 3)
        self.assertEqual(tracker.state, 'idle')

    def test_unrecognised_steps_keep_the_batch_in_review(self):
        _, closed, _ = play(frames(200, drill=DRILL, paint=PAINT, empty=[(160, 999)]), PARTIAL)
        judgment = closed[0]['judgment']
        self.assertEqual((judgment['status'], judgment['unrecognised']), ('INDETERMINATE', PARTIAL['unrecognised']))
        self.assertEqual({x['outcome'] for x in steps_of(judgment)}, {'done'})

    def test_missed_stack_is_not_reported_before_its_turn(self):
        events, _, _ = play(frames(40, drill=DRILL[:2]))
        self.assertFalse([n for e in events if e['type'] == 'state' for n in e['nodes'][:3] if n['state'] == 'candidate'])

    def test_long_pause_does_not_end_the_batch(self):
        _, closed, tracker = play(frames(75, drill=DRILL))
        self.assertEqual((closed, tracker.state), ([], 'running'))

    def test_missed_stack_goes_to_review(self):
        _, closed, _ = play(frames(200, drill=DRILL, paint=PAINT[:2], empty=[(160, 999)]))
        self.assertEqual(closed[0]['judgment']['status'], 'INDETERMINATE')
        steps = steps_of(closed[0]['judgment'])
        self.assertEqual([x['outcome'] for x in steps], ['done'] * 5 + ['uncertain'])
        self.assertEqual(steps[5]['target'], 'stack-3')

    def test_step_missing_on_every_stack_fails(self):
        _, closed, _ = play(frames(200, drill=DRILL, empty=[(160, 999)]))
        self.assertEqual(closed[0]['judgment']['status'], 'FAIL')

    def test_missed_stack_is_only_unsure_when_the_table_was_out_of_sight(self):
        _, closed, _ = play(frames(200, drill=DRILL, paint=PAINT[:2], empty=[(130, 137), (160, 999)]))
        self.assertEqual(closed[0]['judgment']['status'], 'INDETERMINATE')
        self.assertEqual([x['outcome'] for x in steps_of(closed[0]['judgment'])], ['done'] * 5 + ['uncertain'])

    def test_each_stack_shows_its_own_state(self):
        events, _, _ = play(frames(45, drill=DRILL))
        rows = [[(n['state'], n['field']) for n in e['nodes'][:3]] for e in events if e['type'] == 'state']
        idle, active, done = ('idle', 'todo'), ('active', 'active'), ('done', 'done')
        self.assertIn([active, idle, idle], rows)
        self.assertIn([done, active, idle], rows)

    def test_labels_name_the_stack_and_the_tool(self):
        events, _, _ = play(frames(12, drill=DRILL))
        node = [e for e in events if e['type'] == 'state'][-1]['nodes'][0]
        self.assertEqual((node['name'], node['objects']), ('上摞 · 电动工具预紧接头', ['tank', 'drill']))
        self.assertEqual(node['need'], '用电动工具对 上摞 做「紧固」')


class StackTargetTests(unittest.TestCase):
    """摞编号与“上、中、下”的对应。"""

    def test_a_stack_hidden_at_start_still_gets_its_place(self):
        hidden = [(t, [d for d in found if t >= 6 or d[2] != BOXES[1]]) for t, found in frames(12)]
        run = run_of(hidden)
        self.assertEqual(stack_targets(run.events, run.history, CONFIG['targets']),
                         {'B1-S1': 'stack-1', 'B1-S3': 'stack-2', 'B1-S2': 'stack-3'})

    def test_merged_number_follows_the_stack_it_joined(self):
        events = [{'type': 'stack_added', 'stack': s} for s in 'abcd'] + [{'type': 'stack_merged', 'stack': 'c', 'into': 'b'}]
        history = [(0, [{'id': s} for s in 'abc']), (1, [{'id': s} for s in 'abd'])]
        self.assertEqual(stack_targets(events, history, ['1', '2', '3']), {'a': '1', 'b': '2', 'd': '3', 'c': '2'})


if __name__ == '__main__':
    unittest.main()
