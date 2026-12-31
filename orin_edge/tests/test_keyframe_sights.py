"""整批作业的关键帧：逐帧所见的评级与打分、挑帧、帧环精简、降级说明，以及运行时端到端。

全部用合成检测框和现造的小图，不加载模型、不读录像。
"""
import shutil
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from edge.recognition.batch_actions import BatchObserver, BatchRun
from edge.recognition.sights import NOTES, RANK, grade, score
from edge.records.cycles import CycleStore
from edge.runtime import keyframes
from edge.runtime.live import CycleTracker, EventHub, StationRuntime
from edge.runtime.preview import draw_keyframe, keyframe_jpeg
from edge.tools.config import load_library
from tests.test_batch_actions import BINDING, BOXES, CHECKS, CONFIG, DRILL, PAINT, RECIPE, frame, frames, record
from tests.test_live_keyframes import Sink

STACK = [100, 100, 300, 400]
CAN, PEN = [310, 200, 360, 250], [305, 300, 380, 340]


def sight(t, box=(310, 200, 360, 240), level='ok', confidence=0.9, gap=0.0):
    """一条已评级的所见。"""
    return {'t': t, 'tool': 'drill', 'stack': 'B1-S1', 'box': list(box), 'name': 'shou_zuan', 'confidence': confidence,
            'stackBox': STACK, 'gap': gap, 'level': level}


def graded(detections, raw, tool='paint', visible=True):
    """把同一帧的检测与原始所见送去评级。"""
    raw = [{'t': 1.0, 'tool': tool, 'stack': 's', 'box': b, 'main': main} for b, main in raw]
    return grade(raw, {1.0: ([{'id': 's', 'box': STACK, 'visible': visible}], detections)}, CONFIG)


class GradeTests(unittest.TestCase):
    """评级。"""

    def test_pen_on_the_tank_beats_the_can_beside_it(self):
        got = graded([('red_paint_can', 0.95, CAN), ('paint_pen', 0.5, PEN)], [(CAN, True), (PEN, False)])
        self.assertEqual([(s['level'], s['name']) for s in got], [('ok', 'paint_pen')])

    def test_can_alone_is_partial_and_pen_in_the_can_is_not_marking(self):
        self.assertEqual(graded([('red_paint_can', 0.9, CAN)], [(CAN, True)])[0]['level'], 'partial')
        pen = [320, 190, 380, 240]
        got = graded([('red_paint_can', 0.9, CAN), ('paint_pen', 0.9, pen)], [(pen, False)])
        self.assertEqual(got[0]['level'], 'dip')

    def test_hidden_stack_is_blocked(self):
        self.assertEqual(graded([('shou_zuan', 0.9, CAN)], [(CAN, True)], 'drill', visible=False)[0]['level'], 'blocked')

    def test_every_level_has_a_rank_and_only_ok_has_no_note(self):
        self.assertEqual(set(NOTES), set(RANK))
        self.assertEqual([k for k, v in NOTES.items() if not v], ['ok'])


class ScoreTests(unittest.TestCase):
    """打分。"""

    def test_steady_beats_passing_by(self):
        still = [sight(k / 2) for k in range(5)]
        moving = [sight(k / 2, (310 + 150 * k, 200, 360 + 150 * k, 240)) for k in range(5)]
        self.assertGreater(score(still, 2, 1224), score(moving, 2, 1224))

    def test_level_always_comes_first(self):
        worst_ok = [sight(0, confidence=0.35, gap=0.05)]
        best_partial = [sight(k / 2, level='partial', confidence=1.0) for k in range(5)]
        self.assertGreater(score(worst_ok, 0, 1224), score(best_partial, 2, 1224))

    def test_sampling_rate_does_not_change_the_score(self):
        slow, fast = [sight(k / 2) for k in range(9)], [sight(k / 10) for k in range(41)]
        self.assertAlmostEqual(score(slow, 4, 1224), score(fast, 20, 1224))


class ChooseTests(unittest.TestCase):
    """挑帧与精简。"""

    RING = [(k / 2, str(k / 2).encode()) for k in range(80)]

    def test_looks_at_every_segment_not_only_the_first(self):
        group = [sight(t, level='partial') for t in (1, 1.5, 2)] + [sight(t) for t in (20, 20.5, 21, 21.5, 22)]
        got = keyframes.choose(self.RING, [group], [{'start_s': 1, 'end_s': 2}, {'start_s': 20, 'end_s': 22}], 1224)
        self.assertEqual((got['t'], got['level']), (21, 'ok'))

    def test_never_leaves_the_steps_own_time(self):
        group = [sight(5, confidence=0.5)] + [sight(t) for t in (30, 30.5, 31, 31.5, 32)]
        self.assertEqual(keyframes.choose(self.RING, [group], [{'start_s': 4, 'end_s': 6}], 1224)['t'], 5)

    def test_falls_back_and_says_so(self):
        got = keyframes.choose(self.RING, [], [{'start_s': 4, 'end_s': 6}], 1224)
        self.assertEqual((got['t'], got['level'], got['sight']), (5, 'none', None))
        self.assertIsNone(keyframes.choose(self.RING, [], [], 1224))
        self.assertIsNone(keyframes.choose([], [], [{'start_s': 4, 'end_s': 6}], 1224))

    def test_thinning_keeps_what_choose_would_pick(self):
        group = [sight(k / 2, (310 + 90 * (k % 7), 200, 360 + 90 * (k % 7), 240), confidence=0.5 + (k % 5) / 10)
                 for k in range(60)]
        keep = keyframes.worth_keeping([t for t, _ in self.RING], [group], 0, 30, 1224)
        self.assertLessEqual(len(keep), 6)
        thin = [(t, d) for t, d in self.RING if t in keep]
        span = [{'start_s': 0, 'end_s': 29.5}]
        self.assertEqual(keyframes.choose(thin, [group], span, 1224), keyframes.choose(self.RING, [group], span, 1224))


class SightCollectionTests(unittest.TestCase):
    """批识别顺带攒下的所见。"""

    def test_sights_do_not_depend_on_how_frames_are_fed(self):
        plan = frames(60, drill=DRILL)
        whole, pieces = BatchRun(CONFIG), BatchRun(CONFIG)
        whole.feed(plan)
        for k in range(0, len(plan), 7):
            pieces.feed(plan[k:k + 7])
        for run in (whole, pieces):
            run.segments(final=True)
            self.assertEqual(run.recent, {})
        self.assertTrue(whole.sights)
        self.assertEqual(whole.sights, pieces.sights)

    def test_tool_left_on_the_table_is_never_a_sight(self):
        run = BatchRun(CONFIG)
        lying = ('shou_zuan', 0.9, [BOXES[0][2] + 10, 200, BOXES[0][2] + 70, 240])
        run.feed([(k / 2, frame(k / 2) + [lying]) for k in range(80)])
        run.segments(final=True)
        self.assertEqual(sum(len(g) for g in run.sights.values()), 0)

    def test_observer_gives_only_the_asked_step_and_stack(self):
        observe = BatchObserver(RECIPE, BINDING, 's', tuple(CHECKS))
        self.assertEqual(observe.sights('mark', 'stack-1'), [])
        observe({'parts': {t: record(d) for t, d in frames(130, drill=DRILL, paint=PAINT)}}, 0, 130)
        self.assertEqual({(s['tool'], s['stack']) for g in observe.sights('pretighten-couplings', 'stack-2') for s in g},
                         {('drill', 'B1-S2')})


class DrawTests(unittest.TestCase):
    """出图。"""

    def test_boxes_follow_the_scale_and_rotation(self):
        data = keyframe_jpeg(np.zeros((1000, 2448, 3), np.uint8))
        shown = cv2.imdecode(np.frombuffer(draw_keyframe(data, [((200, 100, 600, 300), '')], 2448, 90), np.uint8), 1)
        self.assertEqual(shown.shape[:2], (1224, 500))
        self.assertGreater(shown[200, 350].max(), 100)    # 原图左下角 (200, 300) → 缩半、右转后的 (350, 100) 一侧竖边
        self.assertLess(shown[1000, 100].max(), 40)

    def test_note_is_drawn_and_bad_data_gives_nothing(self):
        data = keyframe_jpeg(np.zeros((400, 600, 3), np.uint8))
        self.assertNotEqual(draw_keyframe(data, [], 600), draw_keyframe(data, [], 600, note='未拍到工具'))
        self.assertIsNone(draw_keyframe(b'\xff\xd8bad', [], 600))


class RuntimeTests(unittest.TestCase):
    """运行时：实时上传、轮记录、精简。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store, self.sink = CycleStore(self.tmp), Sink()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_batch(self, plan):
        """逐拍推进一整批，返回 (运行时, 环里最多有几张图, 轮记录里的关键帧)。"""
        hub = EventHub()
        hub.add_sink(self.sink)
        cycle = {'mode': 'kernel_complete', 'idleTimeoutS': 20}
        station = {'id': 'station40', 'source': {'kind': 'file', 'video': None}, 'cycle': cycle,
                   'deploy': {}, 'developmentTrust': sorted(CHECKS)}
        rt = StationRuntime(station, RECIPE, BINDING, load_library()['atoms'], None, None, self.store, hub)
        self.assertIs(rt.keyframe, keyframe_jpeg)
        rt.observe = BatchObserver(RECIPE, BINDING, 'station40', tuple(CHECKS))
        rt.tracker = CycleTracker(RECIPE, BINDING, rt.atoms, 'station40', cycle, rt.observe)
        rt.frame_width, image = 1224, rt.keyframe(np.zeros((1024, 1224, 3), np.uint8))
        saved, most = {}, 0
        rt.write = lambda closed: saved.update(rt.save_keyframes('station40-20261229-000000-abcd', closed)) or {}
        rt.publish_closed = lambda record: None
        for t, detections in plan:
            rt.tracker.add(t, {'parts': record(detections)})
            rt.ring.append((t, image))
            if t == int(t):
                rt.judge(t)
            most = max(most, len(rt.ring))
        return rt, most, saved

    def test_each_step_gets_one_working_frame_and_the_ring_stays_small(self):
        rt, most, saved = self.run_batch(frames(200, drill=DRILL, paint=PAINT, empty=[(160, 999)]))
        self.assertEqual(len(saved), 6)
        for i, (_, a, b) in enumerate(DRILL):
            item = saved[f'pretighten-couplings@stack-{i + 1}']
            self.assertEqual(item['level'], 'ok')
            self.assertTrue(a <= item['t'] < b, item)
        self.assertEqual({saved[f'mark@stack-{i}']['level'] for i in (1, 2, 3)}, {'partial'})   # 只有漆罐，没拍到漆笔
        self.assertLess(most, 110)      # 不精简会有 320 张
        folder = self.store.keyframe_dir('station40', 'station40-20261229-000000-abcd')
        self.assertEqual(len(list(folder.glob('*.jpg'))), 6)

    def test_live_frames_are_replaced_only_by_clearly_better_ones(self):
        self.run_batch(frames(75, drill=DRILL))
        names = [f['file'] for f in self.sink.frames]
        self.assertEqual(len(set(names)), 3)
        self.assertLessEqual(max(names.count(n) for n in names), 3)


if __name__ == '__main__':
    unittest.main()
