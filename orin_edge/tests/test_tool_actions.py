"""工具动作识别的单元测试：静置排除、判摞、合并、路过与辅助物；另含评测口径。全部用合成框。"""
import unittest

from edge.recognition.tool_actions import ToolActions, box_gap, stack_beside, stack_worked_on
from edge.tools.replay_actions import rates, replay, score, truth_actions

STACKS = [{'id': 'S1', 'box': [350, 5, 720, 387]}, {'id': 'S2', 'box': [483, 425, 720, 740]}]
AT_S1, AT_S2 = [730, 100, 830, 250], [730, 500, 830, 650]
RESTING, CAN = [10, 720, 60, 830], [725, 500, 775, 550]


def shake(box, i):
    """手持工具来回晃动：相邻帧相差 40 像素。"""
    d = 40 * (i % 3)
    return [box[0], box[1] + d, box[2], box[3] + d]


class Case(unittest.TestCase):
    """公共的送帧工具：每 0.5 秒一帧。"""

    def run_tool(self, mode, frames, support=(), **settings):
        """frames: 每帧的工具框列表；support: 每帧的辅助物框列表。返回全部作业段。"""
        actions, out = ToolActions({'tool': {'mode': mode}}, 1224, settings), []
        for i, boxes in enumerate(frames):
            extra = {'tool': support[i]} if i < len(support) else None
            out += actions.update(i * 0.5, {'tool': boxes}, STACKS, extra)
        return out + actions.flush()


class StackChoiceTests(Case):
    """工具属于哪一摞。"""

    def test_gap(self):
        self.assertEqual(box_gap([0, 0, 10, 10], [13, 14, 20, 20]), 5)
        self.assertEqual(box_gap([0, 0, 10, 10], [5, 5, 20, 20]), 0)

    def test_long_tool_between_stacks_goes_to_the_one_it_lies_along(self):
        wrench = [727, 330, 850, 590]   # 离上面那摞更近，但主要伸在下面那摞旁边
        self.assertEqual(stack_worked_on(wrench, STACKS, 61), 'S2')

    def test_object_set_down_goes_to_the_nearest(self):
        self.assertEqual(stack_beside([680, 388, 730, 415], STACKS, 61), 'S1')
        self.assertEqual(stack_beside([680, 395, 730, 424], STACKS, 61), 'S2')

    def test_out_of_reach_is_none(self):
        self.assertIsNone(stack_worked_on(RESTING, STACKS, 61))
        self.assertIsNone(stack_beside(RESTING, STACKS, 61))


class MovingToolTests(Case):
    """moving 口径：扳手、电动工具。"""

    def test_working_tool_is_reported_with_real_times(self):
        found = self.run_tool('moving', [[]] * 10 + [[shake(AT_S1, i)] for i in range(20)] + [[]] * 40)
        self.assertEqual([(s['stack'], s['start_s'], s['end_s']) for s in found], [('S1', 5.0, 14.5)])

    def test_tool_lying_next_to_a_stack_is_ignored(self):
        self.assertEqual(self.run_tool('moving', [[AT_S2]] * 40), [])

    def test_resting_tool_partly_hidden_or_flickering_is_ignored(self):
        hidden = [735, 520, 780, 560]
        frames = [[AT_S2]] * 20 + [[hidden]] * 6 + [[], [hidden], [], [], [AT_S2]] * 6
        self.assertEqual(self.run_tool('moving', frames), [])

    def test_second_tool_in_hand_is_found_while_first_one_rests(self):
        found = self.run_tool('moving', [[AT_S2, shake(AT_S1, i)] for i in range(24)])
        self.assertEqual([s['stack'] for s in found], ['S1'])

    def test_short_pause_is_merged_and_long_pause_splits(self):
        work = [[shake(AT_S1, i)] for i in range(10)]
        self.assertEqual(len(self.run_tool('moving', work + [[]] * 8 + work)), 1)
        self.assertEqual(len(self.run_tool('moving', work + [[]] * 20 + work)), 2)

    def test_brief_pass_by_another_stack_does_not_split(self):
        work = [[shake(AT_S1, i)] for i in range(10)]
        found = self.run_tool('moving', work + [[AT_S2], [shake(AT_S2, 1)]] + work)
        self.assertEqual([s['stack'] for s in found], ['S1'])

    def test_moving_on_to_the_next_stack_starts_a_new_action(self):
        found = self.run_tool('moving', [[shake(AT_S1, i)] for i in range(12)] + [[shake(AT_S2, i)] for i in range(12)])
        self.assertEqual([(s['stack'], s['start_s']) for s in found], [('S1', 0.0), ('S2', 6.0)])

    def test_tool_lost_between_two_handheld_sightings_is_noted(self):
        actions = ToolActions({'tool': {'mode': 'moving'}}, 1224)
        for i in range(60):   # 5～11 秒没检出，前后都在手里；25 秒起放在台面不动
            box = [] if 10 <= i < 22 else [AT_S2] if i >= 40 else [shake(AT_S1, i)]
            actions.update(i * 0.5, {'tool': box}, STACKS)
        actions.flush()
        self.assertEqual(actions.unseen, [{'tool': 'tool', 'start_s': 4.5, 'end_s': 11.0}])

    def test_finished_action_is_reported_while_the_next_one_is_still_going(self):
        actions, reported = ToolActions({'tool': {'mode': 'moving'}}, 1224), []
        for i in range(80):   # 0～6 秒在 S1，之后一直在 S2 做到 40 秒
            box = shake(AT_S1 if i < 12 else AT_S2, i)
            reported += [(s['stack'], i * 0.5) for s in actions.update(i * 0.5, {'tool': [box]}, STACKS)]
        self.assertEqual(reported, [('S1', 16.0)])


class NearToolTests(Case):
    """near 口径：漆罐与漆笔。"""

    def test_can_set_down_beside_a_stack_counts(self):
        found = self.run_tool('near', [[RESTING]] * 10 + [[CAN]] * 20 + [[RESTING]] * 20)
        self.assertEqual([(s['stack'], s['start_s'], s['end_s']) for s in found], [('S2', 5.0, 14.5)])

    def test_pen_alone_is_ignored_but_fills_gaps_when_the_can_was_there(self):
        pen = [[[730, 600, 760, 620]]] * 60
        self.assertEqual(self.run_tool('near', [[]] * 20, support=pen), [])
        found = self.run_tool('near', [[CAN]] * 6 + [[]] * 16 + [[CAN]] * 6, support=pen)
        self.assertEqual([(s['start_s'], s['end_s']) for s in found], [(0.0, 13.5)])

    def test_bad_configuration_is_rejected(self):
        for tools, settings in (({'t': {'mode': 'waving'}}, {}), ({'t': {'mode': 'near', 'speed': 1}}, {}),
                                ({'t': {'mode': 'near'}}, {'reach': 1})):
            with self.assertRaises(ValueError):
                ToolActions(tools, 1224, settings)


class ReplayScoreTests(unittest.TestCase):
    """离线回放与对照口径。"""

    def test_truth_rows_merge_only_within_the_same_stack(self):
        row = lambda a, b, p, tool='wrench': {'tool': tool, 'position': p, 'start': a, 'end': b}   # noqa: E731
        got = truth_actions([row(0, 5, 1), row(8, 12, 1), row(13, 20, 2), row(40, 45, 2), row(50, 60, None)])
        self.assertEqual([(a['start_s'], a['end_s'], a['position']) for a in got], [(0, 12, 1), (13, 20, 2), (40, 45, 2)])

    def test_score_counts_wrong_stack_as_miss(self):
        action = lambda a, b, p: {'tool': 'wrench', 'position': p, 'start_s': a, 'end_s': b}   # noqa: E731
        counts = score('wrench', [action(0, 10, 1), action(20, 30, 2)], [action(0, 10, 1), action(20, 30, 1)])
        self.assertEqual((counts['hitActions'], counts['bothCells'], counts['sameStackCells']), (1, 40, 20))
        self.assertEqual(rates(counts)['stackAccuracy'], 0.5)
        self.assertIsNone(rates(score('drill', [], []))['timeRecall'])

    def test_replay_maps_classes_from_config(self):
        config = {'stack': {'classes': ['tank'], 'expected': 2}, 'frameWidth': 1224,
                  'tools': {'paint': {'classes': ['can'], 'supportClasses': ['pen'], 'mode': 'near'}}}
        frames = [(i * 0.5, [['tank', .9, STACKS[0]['box']], ['tank', .9, STACKS[1]['box']]] +
                   ([['can', .8, CAN]] if 10 <= i < 30 else [['pen', .8, CAN]])) for i in range(60)]
        events, segments, history = replay(frames, {**config, "frameWidth": 1224})
        self.assertEqual([e['type'] for e in events], ['batch_started', 'stack_added', 'stack_added'])
        self.assertEqual([(s['tool'], s['position'], s['start_s']) for s in segments], [('paint', 2, 5.0)])
        self.assertEqual(len(history), 60)


if __name__ == '__main__':
    unittest.main()
