"""轮进行中的实时关键帧：挑帧规则、轮标识、何时上传与重传、旋转方向。

识别用 tests.fixtures 的合成事件流代替，画面是现造的小图；只验证 Orin 侧挑帧与交给总线的过程，
看板如何接收与显示不在这里测。
"""
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from edge.capture.video_source import LatestFrame
from edge.records.cycles import CycleStore
from edge.runtime import keyframes
from edge.runtime.live import CycleTracker, EventHub, StationRuntime, rotate_preview
from tests.test_edge_live import FakeFacts, FakeSource, STATION, acts, feed, scripted, setup

CYCLE = {'mode': 'kernel_complete', 'idleTimeoutS': 120}


class PickTest(unittest.TestCase):
    """挑帧规则本身，不涉及画面。"""

    def test_node_key_and_file_name(self):
        """验证有无目标时的节点键，以及文件名里 @ 换成双下划线。"""
        self.assertEqual(keyframes.node_key({'check': 'dip-paint', 'target': None}), 'dip-paint')
        self.assertEqual(keyframes.node_key({'check': 'mark', 'target': 'port_A'}), 'mark@port_A')
        self.assertEqual(keyframes.file_name('dip-paint'), 'dip-paint.jpg')
        self.assertEqual(keyframes.file_name('mark@port_A'), 'mark__port_A.jpg')

    def test_pick_takes_the_nearest_frame_within_the_limit(self):
        """验证取离中点最近的帧；差距上限是 5 秒与观察时长中较大的那个，超过就不给图。"""
        ring = [(1.0, b'a'), (4.0, b'b'), (9.0, b'c')]
        self.assertEqual(keyframes.pick(ring, {'start_s': 3.0, 'end_s': 6.0}), (4.0, b'b'))
        self.assertEqual(keyframes.pick(ring, {'start_s': 13.5, 'end_s': 14.5}), (9.0, b'c'))
        self.assertIsNone(keyframes.pick(ring, {'start_s': 14.0, 'end_s': 15.0}))
        self.assertEqual(keyframes.pick(ring, {'start_s': 11.0, 'end_s': 19.0}), (9.0, b'c'))
        self.assertIsNone(keyframes.pick([], {'start_s': 1.0, 'end_s': 2.0}))


class CycleKeyTest(unittest.TestCase):
    """轮标识：放在哪、何时有、何时变。"""

    def tracker(self, actions, recipe, binding, atoms):
        return CycleTracker(recipe, binding, atoms, 'station40-camera', CYCLE, scripted(actions))

    def test_key_is_carried_by_events_and_status_and_changes_every_cycle(self):
        """验证开轮事件、状态事件与 status() 带同一个标识，换轮后改变，轮之间为 None。"""
        _, recipe, binding, atoms, actions = setup('normal')
        span = max(o['end_s'] for o in actions) + 10
        second = [{**o, 'id': f"b-{o['id']}", 'start_s': o['start_s'] + span, 'end_s': o['end_s'] + span}
                  for o in actions]
        tracker = self.tracker(actions + second, recipe, binding, atoms)
        self.assertIsNone(tracker.status()['cycleKey'])
        first_events, closed = feed(tracker, acts(actions)[-1]['end_s'] + 2)
        self.assertEqual(len(closed), 1)
        self.assertEqual((tracker.status()['cycleKey'], tracker.last_view), (None, None))
        events, _ = feed(tracker, acts(second)[1]['end_s'], start=acts(actions)[-1]['end_s'] + 2.5)
        keys = [{e['cycleKey'] for e in part if e['type'] in ('cycle_started', 'state')}
                for part in (first_events, events)]
        self.assertEqual([len(k) for k in keys], [1, 1])
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(keys[1], {tracker.status()['cycleKey']})
        for key in keys[0] | keys[1]:
            self.assertRegex(key, re.compile(r'\A[A-Za-z0-9-]{1,40}\Z'))

    def test_restart_does_not_repeat_the_key(self):
        """验证 Orin 重启（重建 CycleTracker）后同样是第一轮，标识也不同。"""
        _, recipe, binding, atoms, actions = setup('normal')
        trackers = [self.tracker(actions, recipe, binding, atoms) for _ in range(2)]
        for tracker in trackers:
            feed(tracker, 10)
        self.assertEqual([t.count for t in trackers], [1, 1])
        self.assertNotEqual(trackers[0].cycle_key, trackers[1].cycle_key)

    def test_discard_and_force_close_clear_the_key_and_view(self):
        """验证复位与强制收尾之后，标识和最近一拍的视图都清空。"""
        _, recipe, binding, atoms, actions = setup('normal')
        for finish in (lambda t: t.discard(), lambda t: t.force_close('window_end')):
            tracker = self.tracker(actions, recipe, binding, atoms)
            feed(tracker, 10)
            self.assertIsNotNone(tracker.last_view)
            self.assertIsNotNone(finish(tracker))
            self.assertEqual((tracker.cycle_key, tracker.last_view), (None, None))


class Sink:
    """总线 sink：按先后记下事件与关键帧。"""

    def __init__(self):
        self.events, self.frames = [], []

    def on_event(self, event):
        self.events.append(event)

    def on_jpeg(self, data):
        pass

    def on_keyframe(self, item):
        self.frames.append(item)


class LiveKeyframeTest(unittest.TestCase):
    """StationRuntime 在轮进行中把哪些帧交给总线。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store, self.sink = CycleStore(self.tmp), Sink()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def runtime(self, stream, until=1.0, source=None, facts=FakeFacts, keyframe=lambda f: b'key', configured=None):
        station, recipe, binding, atoms = configured or setup()[:4]
        station = {**station, 'source': {'kind': 'file', 'video': None}, 'cycle': CYCLE}
        hub = EventHub()
        hub.add_sink(self.sink)
        return StationRuntime(station, recipe, binding, atoms, source or (lambda: FakeSource(until)), facts,
                              self.store, hub, observe=scripted(stream), preview=lambda *a: b'jpg', keyframe=keyframe)

    def play(self, stream, until):
        """按真实主循环跑完一段假录像。"""
        rt = self.runtime(stream, until)
        rt.start()
        rt.thread.join(timeout=60)
        self.assertEqual(rt.state, 'stopped', rt.error)
        return rt

    def manual(self, stream):
        """不起线程的运行时，由 drive 逐拍推进。"""
        rt = self.runtime(stream)
        rt.source = FakeSource(1)
        rt.tracker = CycleTracker(rt.recipe, rt.binding, rt.atoms, 'station40-camera', CYCLE, rt.observe)
        return rt

    def drive(self, rt, start, until):
        """每 0.5 秒存一帧、判一拍，帧内容就是它的时间。"""
        t = start
        while t <= until:
            rt.tracker.add(t, {})
            rt.ring.append((t, str(t).encode()))
            rt.judge(t)
            t += 0.5

    def times(self, name):
        return [f['t'] for f in self.sink.frames if f['file'] == name]

    def test_each_step_is_sent_once_and_matches_the_record(self):
        """验证每步只传一次、标识与开轮事件一致，且与收尾时存进轮记录的帧相差不超过 1 秒。"""
        self.play(setup('normal')[4], 60)
        record = self.store.cycles(STATION, ('replay',))[0]
        saved = {item['file']: item['t'] for item in record['keyframes'].values()}
        names = [f['file'] for f in self.sink.frames]
        self.assertGreater(len(names), 5)
        self.assertEqual(len(names), len(set(names)))
        for frame in self.sink.frames:
            self.assertLessEqual(abs(frame['t'] - saved[frame['file']]), 1.0, frame['file'])
        started = next(e for e in self.sink.events if e['type'] == 'cycle_started')
        self.assertEqual({f['cycle'] for f in self.sink.frames}, {started['cycleKey']})

    def test_nothing_is_sent_on_the_beat_that_closes_the_cycle(self):
        """验证最后一步与收轮在同一拍时不再发实时帧，它的图只随轮记录上传。"""
        actions = setup('normal')[4]
        last = acts(actions)[-1]
        rt = self.manual(actions)
        self.drive(rt, 0.0, last['start_s'])
        sent = len(self.sink.frames)
        rt.ring.append((last['end_s'], b'last'))
        rt.tracker.add(last['end_s'], {})
        rt.judge(last['end_s'])
        self.assertEqual(rt.tracker.state, 'idle')
        self.assertEqual(len(self.sink.frames), sent)

    def test_dropped_step_has_no_keyframe(self):
        """验证漏做的步骤始终没有图，其他做过的步骤有。"""
        _, recipe, _, _, actions = setup('missing')
        self.play(actions, 60)
        done = {o['fixtureCheckId'] for o in acts(actions)}
        dropped = {c['id'] for card in recipe['cards'] for c in card['checks']} - done
        self.assertTrue(dropped)
        sent = {re.split(r'__|\.jpg', f['file'])[0] for f in self.sink.frames}
        self.assertTrue(sent)
        self.assertFalse(sent & dropped)

    def test_candidate_evidence_alone_is_not_sent(self):
        """验证只有候选级证据、仍算待执行的步骤不上传。"""
        actions = [{**o, 'trusted': False, 'status': 'predicted', 'completed': None} if o.get('action') else o
                   for o in setup('normal')[4]]
        rt = self.manual(actions)
        self.drive(rt, 0.0, 12.0)
        todo = {n['check'] for n in rt.tracker.snapshot['nodes'] if n['field'] == 'todo'}
        seen = {o['check'] for o in rt.tracker.last_view['observations'] if o.get('check')} \
            or {c for c in rt.tracker.last_view['step'].values()}
        self.assertTrue(todo & seen, '前提：至少有一步只看到候选证据')
        self.assertFalse(todo & {f['file'][:-len('.jpg')] for f in self.sink.frames})

    def test_next_cycle_starts_over_with_a_new_key(self):
        """验证第二轮重新上传各步骤，标识与第一轮不同，没有混用。"""
        actions = setup('normal')[4]
        span = max(o['end_s'] for o in actions) + 10
        second = [{**o, 'id': f"b-{o['id']}", 'start_s': o['start_s'] + span, 'end_s': o['end_s'] + span}
                  for o in actions]
        self.play(actions + second, acts(second)[-1]['end_s'] + 3)
        keys = list(dict.fromkeys(f['cycle'] for f in self.sink.frames))
        self.assertEqual(len(keys), 2)
        by_cycle = [{f['file'] for f in self.sink.frames if f['cycle'] == key} for key in keys]
        self.assertEqual(by_cycle[0], by_cycle[1])
        self.assertTrue(all(f['t'] >= span for f in self.sink.frames if f['cycle'] == keys[1]))

    def long_first_action(self):
        """第一步拖到 12 秒长、其余步骤不发生的事件流，返回 (事件流, 这一步的开始, 文件名)。"""
        first = acts(setup('normal')[4])[0]
        return [{**first, 'end_s': first['start_s'] + 12}], first['start_s'], f"{first['fixtureCheckId']}.jpg"

    def test_resend_only_when_the_picked_frame_moves(self):
        """验证观察变长、挑出的帧移动超过 2 秒才重传，最后一张与收尾时存的相差不超过 2 秒。"""
        stream, start, name = self.long_first_action()
        rt = self.manual(stream)
        self.drive(rt, 0.0, start + 14)
        times = self.times(name)
        self.assertGreater(len(times), 1)
        self.assertTrue(all(b - a > 2.0 for a, b in zip(times, times[1:])), times)
        self.assertLessEqual(abs(times[-1] - (start + 6)), 2.0)

    def test_clear_cache_never_replaces_a_sent_frame_with_a_farther_one(self):
        """验证清掉帧环后，不会拿离得更远的帧替换已经传过的图。"""
        actions = setup('normal')[4]
        first = acts(actions)[0]
        rt = self.manual(actions)
        self.drive(rt, 0.0, first['end_s'] + 1)
        name = f"{first['fixtureCheckId']}.jpg"
        self.assertEqual(len(self.times(name)), 1)
        self.assertGreater(rt.clear_cache()['cleared'], 0)
        self.drive(rt, first['end_s'] + 3, first['end_s'] + 4)
        self.assertEqual(len(self.times(name)), 1)

    def test_reset_starts_a_fresh_record_and_publishes_in_order(self):
        """验证复位后标识清空、作废事件先于下一轮开始，下一轮用新标识上传且不含旧轮的帧。"""
        actions = setup('normal')[4]
        rt = self.manual(actions)
        self.drive(rt, 0.0, 12.0)
        old = rt.status()['cycle']['cycleKey']
        self.assertTrue(self.sink.frames)
        self.assertIsNone(rt.reset()['cycle']['cycleKey'])
        self.sink.frames.clear()
        self.drive(rt, 12.5, 24.0)
        self.assertNotEqual(rt.tracker.cycle_key, old)
        self.assertEqual({f['cycle'] for f in self.sink.frames}, {rt.tracker.cycle_key})
        self.assertTrue(all(f['t'] >= 12.0 for f in self.sink.frames))
        kinds = [e['type'] for e in self.sink.events if e['type'].startswith('cycle_')]
        self.assertEqual(kinds, ['cycle_started', 'cycle_discarded', 'cycle_started'])

    def test_same_step_right_after_reset_is_sent_again(self):
        """验证复位后马上重做同一步，即使两次相隔不到 2 秒，新轮也会重新上传。"""
        first = acts(setup('normal')[4])[0]
        stream = [{**first, 'start_s': 5.0, 'end_s': 5.5}, {**first, 'id': 'again', 'start_s': 6.0, 'end_s': 6.5}]
        rt = self.manual(stream)
        self.drive(rt, 0.0, 5.5)
        rt.reset()
        self.drive(rt, 6.0, 7.0)
        times = self.times(f"{first['fixtureCheckId']}.jpg")
        self.assertEqual(len(times), 2)
        self.assertLess(times[1] - times[0], 2.0)
        self.assertEqual(len({f['cycle'] for f in self.sink.frames}), 2)

    def test_jump_in_stream_time_gives_no_unrelated_frame(self):
        """验证录像快进后，动作落在没有画面的空档里时不拿别处的帧顶替。"""
        actions = setup('normal')[4]
        first, second = acts(actions)[:2]
        shift = 40
        stream = [first, {**second, 'start_s': second['start_s'] + shift, 'end_s': second['end_s'] + shift}]
        rt = self.manual(stream)
        self.drive(rt, 0.0, first['end_s'] + 1)
        self.drive(rt, second['end_s'] + shift + 8, second['end_s'] + shift + 10)
        self.assertEqual({f['file'] for f in self.sink.frames}, {f"{first['fixtureCheckId']}.jpg"})

    def test_manual_skip_while_paused_sends_the_frame(self):
        """验证暂停时强制跳过一步也会立刻补判并上传它的关键帧，轮标识不变。"""
        actions = setup('normal')[4]
        rt = self.manual(actions)
        self.drive(rt, 0.0, acts(actions)[0]['end_s'] + 1)
        key = rt.tracker.cycle_key
        rt.pause()
        done = {f['file'] for f in self.sink.frames}
        check = next(c for card in rt.recipe['cards'] for c in card['checks']
                     if c['requirement']['type'] == 'coverage' and f"{c['id']}.jpg" not in done)
        rt.skip({'check': check['id'], 'target': rt.binding['roles'][check['targets']][0], 'by': '张工'})
        self.assertIn(f"{check['id']}.jpg", {f['file'] for f in self.sink.frames} - done)
        self.assertEqual({f['cycle'] for f in self.sink.frames}, {key})


class RotationTest(unittest.TestCase):
    """关键帧方向：与看板预览同向，不受有没有独立预览线程影响。"""

    def test_keyframes_are_upright_with_and_without_a_preview_worker(self):
        """验证四种角度、有无预览线程时，环里每一帧方向都相同且已转正，识别拿到的始终是原帧。"""
        raw = np.zeros((48, 64, 3), np.uint8)
        raw[0, :10] = 255   # 左上角一条横线，转没转、转了几度都分得清

        class Source(FakeSource):
            def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
                got = super().frame_at_or_after(t_min, timeout, frame_min)
                return got and (raw.copy(), *got[1:])

        class RealtimeSource(Source):
            """带 latest 的源会让运行时另起预览线程。"""
            realtime = True

            def __init__(self, until):
                super().__init__(until)
                self.latest = LatestFrame()
                self.latest.put(raw.copy(), 0.0, 1)

        sampled = []

        class Facts(FakeFacts):
            def sample(self, frame, sample_t, t):
                sampled.append(np.array_equal(frame, raw))
                return super().sample(frame, sample_t, t)

        station, recipe, binding, atoms = setup()[:4]
        station = {**station, 'source': {'kind': 'file', 'video': None}, 'cycle': CYCLE}
        for rotation in (0, 90, 180, 270):
            expected = rotate_preview(raw, [], rotation)[0]
            for source in (Source, RealtimeSource):
                with self.subTest(rotation=rotation, source=source.__name__), tempfile.TemporaryDirectory() as tmp:
                    rt = StationRuntime(station, recipe, binding, atoms, lambda: source(3.0), Facts,
                                        CycleStore(Path(tmp)), EventHub(), observe=lambda *a: [],
                                        preview=lambda *a: b'jpg', keyframe=lambda f: (f.shape, f.tobytes()))
                    rt.set_preview_rotation(rotation)
                    rt.start()
                    rt.thread.join(timeout=30)
                    self.assertEqual(rt.state, 'stopped', rt.error)
                    self.assertEqual(rt.preview_worker is not None, source is RealtimeSource)
                    self.assertGreater(len(rt.ring), 3)
                    self.assertEqual({data for _, data in rt.ring}, {(expected.shape, expected.tobytes())})
                    self.assertTrue(np.array_equal(rt.last_frame, raw))
        self.assertTrue(sampled and all(sampled))


if __name__ == '__main__':
    unittest.main()
