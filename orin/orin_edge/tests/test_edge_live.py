"""实时运行时：轮切分、轮记录、事件与视频源，跑在合成事件流和现生成的录像上。

识别被替换成 tests.fixtures 的合成事件流（按窗口裁剪），内核照常判定；这里不涉及识别精度。
测试视频是临时写出来的，相机由假视频源代替，不需要真实录像或真实相机。
边界：只验证运行时的流程与状态，不连 RTSP，也不测真实推理耗时。
"""
import asyncio
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import edge.tools.config
from edge.station import runtime_state, stations, workorders
from edge.records.cycles import CycleStore
from edge.runtime.live import (CycleTracker, EventHub, LiveManager, PreviewWorker, StationRuntime,
                               recognition_observer, rotate_preview)
from edge.capture.video_source import FileSource, LatestFrame
from tests.fixtures import fixture

STATION = 'station40'


def setup(case='normal', offset=5.0):
    """取当前上线的工艺／绑定／动作库，并把合成事件流整体平移到 offset 之后。"""
    station = stations.load(STATION)
    recipe, binding = stations.published(station)
    atoms = edge.tools.config.load_library()['atoms']
    sim = fixture(recipe, binding, case)['observations']
    # 夹具里的 idle 证据保证视频是完整观测的，所以"没看到"就等于"没做"。
    shifted = [{**o, 'start_s': o['start_s'] + offset, 'end_s': o['end_s'] + offset} for o in sim]
    return station, recipe, binding, atoms, sorted(shifted, key=lambda o: o['start_s'])


def scripted(stream):
    """按 [start, end] 窗口把合成事件流裁出来，模拟一个实时观察者。"""
    def observe(facts, start, end):
        seen = []
        for o in stream:
            if o.get('action') and start - 1e-6 <= o['start_s'] < end:
                seen.append({**o, 'end_s': min(o['end_s'], end)})
            elif not o.get('action') and o['end_s'] > start and o['start_s'] < end:
                seen.append({**o, 'start_s': max(o['start_s'], start), 'end_s': min(o['end_s'], end)})
        return seen
    return observe


def acts(stream):
    """只留下带动作的事件（去掉 idle 证据）。"""
    return [o for o in stream if o.get('action')]


def feed(tracker, until, step=0.5, judge_every=1.0, start=0.0):
    """按 step 步长把 tracker 驱动到 until，按 judge_every 判定一次，返回事件与闭合的轮。"""
    events, closed, t, last = [], [], start, None
    while t <= until + 1e-9:
        tracker.add(t, {})
        if last is None or t - last >= judge_every - 1e-9:
            e, c = tracker.step(t)
            events += e
            if c:
                closed.append(c)
            last = t
        t = round(t + step, 6)
    return events, closed


class CycleTrackerTest(unittest.TestCase):
    """轮切分：首次动作开轮、完成或空转超时收轮、下一轮只取上一轮结束之后的事件。"""

    def test_cycle_starts_at_first_action_and_ends_when_complete(self):
        """验证轮在第一次动作时开始、内核判定完成时结束，事件里一次 cycle_started 与每步一条 step_done。"""
        station, recipe, binding, atoms, actions = setup('normal')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 120}, scripted(actions))
        events, closed = feed(tracker, acts(actions)[-1]['end_s'] + 5)
        self.assertEqual(len(closed), 1)
        c = closed[0]
        self.assertEqual(c['start'], acts(actions)[0]['start_s'])
        self.assertEqual(c['reason'], 'complete')
        self.assertEqual(c['judgment']['status'], 'PASS')
        self.assertAlmostEqual(c['end'], max(o['end_s'] for o in acts(actions)), places=3)
        kinds = [e['type'] for e in events]
        self.assertEqual(kinds.count('cycle_started'), 1)
        self.assertEqual(kinds.count('step_done'), len(c['judgment']['nodes']))
        self.assertEqual(tracker.state, 'idle')

    def test_incomplete_cycle_ends_after_idle_timeout(self):
        """验证未完成的轮在 idleTimeoutS 未到时不结束，超过后按 idle_timeout 收轮并判 FAIL。"""
        station, recipe, binding, atoms, actions = setup('missing')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 10}, scripted(actions))
        last = max(o['end_s'] for o in acts(actions))
        _, closed = feed(tracker, last + 9)
        self.assertEqual(closed, [])
        _, closed = feed(tracker, last + 12, start=last + 9.5)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]['reason'], 'idle_timeout')
        self.assertEqual(closed[0]['judgment']['status'], 'FAIL')
        self.assertAlmostEqual(closed[0]['end'], last, places=3)

    def test_issue_event_keeps_its_type_and_names_the_issue(self):
        """验证早做触发的事件 type 固定是 issue、问题类型在 issue 字段，同一问题只发一次。

        看板按 type == 'issue' 弹提醒；问题自身的 type 曾经把它覆盖掉，导致现场从不报警。
        """
        station, recipe, binding, atoms, actions = setup('early')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 10}, scripted(actions))
        events, closed = feed(tracker, max(o['end_s'] for o in acts(actions)) + 12)
        issues = [e for e in events if e['type'] == 'issue']
        self.assertTrue(any(e['issue'] == 'wrong_order' and e['label'] and e['message'] for e in issues), issues)
        keys = [(e['issue'], e['label'], e['target_id'], e['message']) for e in issues]
        self.assertEqual(len(keys), len(set(keys)))
        known = {'cycle_started', 'state', 'step_done', 'issue'}
        self.assertEqual({e['type'] for e in events} - known, set())

    def test_steps_not_reached_yet_are_not_reported_as_issues(self):
        """验证轮进行中还没做到的步骤不发提醒；快照里照旧保留内核给出的问题。"""
        station, recipe, binding, atoms, actions = setup('normal')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 120}, scripted(actions))
        events, _ = feed(tracker, acts(actions)[1]['end_s'] + 1)
        self.assertEqual(tracker.state, 'running')
        self.assertIn('missing_step', {i['type'] for i in tracker.snapshot['issues']})
        self.assertEqual([e for e in events if e['type'] == 'issue'], [])

    def test_next_cycle_only_from_actions_after_the_previous_end(self):
        """验证第二轮只用上一轮结束之后的事件，两轮各自判 PASS。"""
        station, recipe, binding, atoms, actions = setup('normal')
        span = max(o['end_s'] for o in actions) + 10
        second = [{**o, 'id': f"b-{o['id']}", 'start_s': o['start_s'] + span, 'end_s': o['end_s'] + span}
                  for o in actions]
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 120}, scripted(actions + second))
        _, closed = feed(tracker, acts(second)[-1]['end_s'] + 3)
        self.assertEqual([c['reason'] for c in closed], ['complete', 'complete'])
        self.assertEqual([c['judgment']['status'] for c in closed], ['PASS', 'PASS'])
        self.assertEqual(closed[1]['start'], acts(second)[0]['start_s'])

    def test_external_mode_waits_for_requests(self):
        """验证 external 模式不会自己开轮：start／end 的先后非法抛 ValueError，手动收的轮记 manual。"""
        station, recipe, binding, atoms, actions = setup('normal')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera', {'mode': 'external'}, scripted(actions))
        _, closed = feed(tracker, 20)
        self.assertEqual((tracker.state, closed), ('idle', []))
        with self.assertRaises(ValueError):
            tracker.request('end')
        tracker.request('start')
        _, closed = feed(tracker, 22, start=20.5)
        self.assertEqual(tracker.state, 'running')
        with self.assertRaises(ValueError):
            tracker.request('start')
        tracker.request('end')
        _, closed = feed(tracker, 24, start=22.5)
        self.assertEqual(closed[0]['reason'], 'manual')
        self.assertEqual(closed[0]['start'], 20.5)


class FakeSource:
    """假的视频源：按时间推进返回全黑帧，不读任何真实视频或相机。"""

    kind = 'file'

    def __init__(self, until, step=0.1):
        self.until, self.step, self.t, self.state, self.size = until, step, 0.0, 'streaming', (64, 48)
        self.frames = 0

    def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
        while True:
            self.t = max(self.t, t_min)
            if self.t > self.until:
                self.state = 'ended'
                return None
            t = round(self.t, 3)
            self.t = round(self.t + self.step, 6)
            self.frames += 1
            if frame_min is not None and self.frames < frame_min:
                continue
            found = (np.zeros((48, 64, 3), np.uint8), t)
            return (*found, self.frames) if frame_min is not None else found

    def describe(self):
        return {'kind': 'fake', 'state': self.state}

    def wall_time(self, t):
        return 1_800_000_000 + t

    def close(self):
        pass


class FakeFacts:
    """假的事实提取器：只回一条空的检测结果，省掉真实推理。"""

    def sample(self, frame, sample_t, t):
        return {'parts': {'source_time_s': sample_t, 'predictions': []}}

    def close(self):
        pass


class ObserverSizeTest(unittest.TestCase):
    """实时相机首帧到达前尺寸未知：观察器要在判定时取尺寸，而不是启动时固化为 None。"""

    def test_size_resolved_when_judging(self):
        """传取值函数时，判定时刻取到的尺寸会传给 build_frames。"""
        size = {'value': None}
        with mock.patch('edge.recognition.engine.build_frames', return_value=[]) as build, \
                mock.patch('edge.recognition.engine.recognize'):
            observe = recognition_observer({}, {'sources': [{'id': 'cam'}]}, 'cam', lambda: size['value'])
            size['value'] = (64, 48)          # 模拟首帧到达后 source.size 才有值
            observe({'parts': {}}, 0.0, 1.0)
        self.assertEqual(build.call_args[0][2], (64, 48))

    def test_missing_size_raises_clear_error(self):
        """相机始终没出帧时给出明确错误，而不是把 None 当尺寸传下去。"""
        observe = recognition_observer({}, {'sources': [{'id': 'cam'}]}, 'cam', lambda: None)
        with self.assertRaises(ValueError) as caught:
            observe({'parts': {}}, 0.0, 1.0)
        self.assertIn('还没有输出任何帧', str(caught.exception))


class StationRuntimeTest(unittest.TestCase):
    """StationRuntime 端到端（假视频源＋假事实）：轮记录落盘、事件、抽样频率与工单信息。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = CycleStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def runtime(self, case, until, cycle=None):
        station, recipe, binding, atoms, actions = setup(case)
        # 这些用例注入 FakeSource 模拟录像回放，显式按 file 源记录成 replay，
        # 不依赖当前工位配置接的是哪一种真实相机。
        station = {**station, 'source': {'kind': 'file', 'video': station['source'].get('video')},
                   'cycle': cycle or {'mode': 'kernel_complete', 'idleTimeoutS': 120}}
        hub = EventHub()
        published = []
        hub.publish = lambda e: published.append(e)
        rt = StationRuntime(station, recipe, binding, atoms, lambda: FakeSource(until), FakeFacts, self.store, hub,
                            observe=scripted(actions), preview=lambda *a: b'jpg', keyframe=lambda f: b'key')
        rt.start()
        rt.thread.join(timeout=60)
        return rt, published, actions

    def test_completed_cycle_is_recorded_with_keyframes(self):
        """验证完整轮落成 replay 来源的 ok 记录、带关键帧文件，并发出 cycle_closed 事件。"""
        rt, published, actions = self.runtime('normal', 60)
        self.assertEqual(rt.state, 'stopped', rt.error)
        records = self.store.cycles(STATION, ('replay',))
        self.assertEqual(len(records), 1)
        r = records[0]
        self.assertEqual((r['source'], r['result'], r['endReason']), ('replay', 'ok', 'complete'))
        self.assertTrue(r['keyframes'])
        first = next(iter(r['keyframes'].values()))
        self.assertTrue((self.store.keyframe_dir(STATION, r['id']) / first['file']).exists())
        self.assertIn('cycle_closed', [e['type'] for e in published])
        self.assertEqual(rt.status()['lastCycle']['id'], r['id'])

    def test_recording_end_closes_the_open_cycle(self):
        """验证录像读到结尾时把未闭合的轮按 window_end 关闭，结果 ng。"""
        rt, _, actions = self.runtime('missing', 20)
        r = self.store.cycles(STATION, ('replay',))[0]
        self.assertEqual((r['endReason'], r['result']), ('window_end', 'ng'))

    def test_preview_rotation_reported_in_status(self):
        """验证预览旋转角度写进状态快照，供看板判断是否还需要页面补转；非法角度拒绝。"""
        rt, _, _ = self.runtime('normal', 20)
        self.assertEqual(rt.status()['previewRotation'], 0)
        rt.set_preview_rotation(180)
        self.assertEqual(rt.status()['previewRotation'], 180)
        with self.assertRaises(ValueError):
            rt.set_preview_rotation(45)

    def test_record_carries_workorder_and_operator(self):
        """验证轮记录带上当前工单与操作员，状态接口也一并返回它们。"""
        workorders.activate(self.store, STATION, {'number': 'WO-9', 'by': '张工'})
        workorders.set_operator(self.store, STATION, {'id': 'OP-1'})
        rt, _, _ = self.runtime('normal', 60)
        self.assertEqual(rt.state, 'stopped', rt.error)
        record = self.store.cycles(STATION, ('replay',))[0]
        self.assertEqual((record['workorder'], record['operator']), ('WO-9', 'OP-1'))
        self.assertEqual(rt.status()['workorder']['number'], 'WO-9')
        self.assertEqual(rt.status()['operator']['id'], 'OP-1')

    def test_samples_every_tenth_source_frame(self):
        """验证 sampleEveryFrames 为 10 时每 10 帧才采样一次（假源按 0.1 秒一帧推进）。"""
        station, recipe, binding, atoms, actions = setup('normal')
        station['runtime'] = {**stations.runtime(station), 'sampleEveryFrames': 10}
        calls = []

        class CountingFacts:
            def sample(self, frame, sample_t, t):
                calls.append(t)
                return {}

            def close(self):
                pass

        rt = StationRuntime(station, recipe, binding, atoms, lambda: FakeSource(1.8), CountingFacts,
                            self.store, EventHub(), observe=scripted(actions),
                            preview=lambda *a: None, keyframe=lambda f: None)
        rt.start()
        rt.thread.join(timeout=10)
        self.assertEqual(rt.state, 'stopped', rt.error)
        self.assertEqual(calls, [0.0, 1.0])


class PreviewTest(unittest.TestCase):
    """预览线程：积压帧只渲染最新的那一帧。"""

    def test_rotate_preview_moves_frame_and_boxes_without_touching_labels(self):
        """验证先转画面再换算框坐标：框跟着画面转，标签文字原样交给后续正向绘制。"""
        frame = np.zeros((4, 6, 3), np.uint8)
        frame[1, 5] = (1, 2, 3)   # 原图 (x=5, y=1) 的像素
        boxes = [((1, 1, 3, 2), '接头 B')]
        rotated, mapped = rotate_preview(frame, boxes, 90)
        self.assertEqual(rotated.shape[:2], (6, 4))
        self.assertEqual(tuple(rotated[5, 2]), (1, 2, 3))   # 顺时针 90 后像素落到 (x'=2, y'=5)
        self.assertEqual(mapped, [((2, 1, 3, 3), '接头 B')])
        flipped, flipped_boxes = rotate_preview(frame, boxes, 180)
        self.assertEqual(flipped.shape[:2], (4, 6))
        self.assertEqual(tuple(flipped[2, 0]), (1, 2, 3))   # 180 后落到 (x'=0, y'=2)
        self.assertEqual(flipped_boxes, [((3, 2, 5, 3), '接头 B')])
        turned, turned_boxes = rotate_preview(frame, boxes, 270)
        self.assertEqual(turned.shape[:2], (6, 4))
        self.assertEqual(tuple(turned[0, 1]), (1, 2, 3))    # 逆时针 90 后落到 (x'=1, y'=0)
        self.assertEqual(turned_boxes, [((1, 3, 2, 5), '接头 B')])
        same, same_boxes = rotate_preview(frame, boxes, 0)
        self.assertIs(same, frame)
        self.assertEqual(same_boxes, boxes)

    def test_preview_worker_supersedes_backlogged_frames(self):
        """验证渲染忙时积压的帧被丢弃，只渲染最新帧（合成的小图，不是真实画面）。"""
        entered, release = threading.Event(), threading.Event()
        rendered = []

        def preview(frame, boxes, width):
            rendered.append(int(frame[0, 0, 0]))
            if len(rendered) == 1:
                entered.set()
                self.assertTrue(release.wait(timeout=2))
            return b'jpeg'

        runtime = SimpleNamespace(
            station={'id': 'test'}, settings={'previewFps': 1000, 'previewWidth': 160},
            source=SimpleNamespace(latest=LatestFrame()), binding={}, recipe={}, preview=preview,
            focus=lambda: None, hub=EventHub(), stop_event=threading.Event())
        worker = PreviewWorker(runtime)
        worker.start()
        runtime.source.latest.put(np.full((2, 2, 3), 1, np.uint8), 0.0, 1)
        self.assertTrue(entered.wait(timeout=2))
        runtime.source.latest.put(np.full((2, 2, 3), 2, np.uint8), 0.001, 2)
        runtime.source.latest.put(np.full((2, 2, 3), 3, np.uint8), 0.002, 3)
        release.set()
        deadline = time.monotonic() + 2
        while len(rendered) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        worker.stop()
        self.assertEqual(rendered, [1, 3])
        self.assertEqual(runtime.hub.jpeg_seq, 2)

    def test_preview_draws_boxes_on_the_frame_they_were_detected_on(self):
        """框画在产生它的那一帧上：慢模型下不再拿最新画面配旧记录，画面与框始终对应。"""
        rendered = []
        runtime = SimpleNamespace(
            station={'id': 'test'}, settings={'previewFps': 1000, 'previewWidth': 160, 'previewStaleS': 30},
            source=SimpleNamespace(latest=LatestFrame()),
            binding={'objects': {'tank': {'model': 'm', 'classes': ['tank']}}}, recipe={},
            preview=lambda frame, boxes, width: rendered.append((int(frame[0, 0, 0]), len(boxes))) or b'jpeg',
            focus=lambda: None, hub=EventHub(), stop_event=threading.Event())
        worker = PreviewWorker(runtime)
        records = {'m': {'predictions': [{'class_name': 'tank', 'bbox_xyxy': [0, 0, 1, 1]}]}}
        worker.offer(np.full((2, 2, 3), 1, np.uint8), 1.0, records)
        worker.start()
        deadline = time.monotonic() + 2
        while not rendered and time.monotonic() < deadline:
            time.sleep(0.01)
        # 之后源里来了更新的画面但没有新的推理结果：不应拿旧框去配新画面
        runtime.source.latest.put(np.full((2, 2, 3), 2, np.uint8), 2.0, 2)
        time.sleep(0.2)
        worker.stop()
        self.assertEqual(rendered, [(1, 1)])
        self.assertIsNone(getattr(runtime, 'state', None))      # 预览线程不该因异常退出并把工位带停


class SourceTest(unittest.TestCase):
    """视频源：相机源走视频流服务、录像循环播放与看板进度跟随。"""

    def test_camera_source_is_recorded_as_live(self):
        """USB/RTSP/MVS 相机源都算实拍（live），只有录像回放记 replay。"""
        for kind, source in (('usb', {'kind': 'usb', 'device': 0}), ('rtsp', {'kind': 'rtsp', 'url': 'rtsp://x'}),
                             ('mvs', {'kind': 'mvs'})):
            with self.subTest(kind=kind):
                station = {'id': 'demo', 'source': source, 'runtime': {}}
                runtime = StationRuntime(station, {}, {'sources': [{'id': 'cam'}]}, [],
                                         lambda: None, lambda: None, None, None)
                self.assertEqual(runtime.record_source(), 'live')

    def test_file_source_loops_with_a_continuous_clock(self):
        """验证录像源循环播放时时间戳单调递增、frame_min 抽取正确，loop=False 读完后状态为 ended。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clip.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (32, 24))
            for k in range(10):
                writer.write(np.full((24, 32, 3), k * 20, np.uint8))
            writer.release()
            source = FileSource(path, realtime=False)
            fourth = source.frame_at_or_after(0.0, frame_min=4)
            self.assertEqual(fourth[2], 4)
            self.assertEqual(source.frames, 4)
            times = []
            t = 0.0
            while t < 2.5:
                frame, t_got = source.frame_at_or_after(t)
                times.append(t_got)
                t = t_got + 0.25
            self.assertGreaterEqual(source.loops, 2)
            self.assertEqual(times, sorted(times))
            self.assertGreater(times[-1], 2.0)
            source.close()
            once = FileSource(path, loop=False, realtime=False)
            self.assertIsNone(once.frame_at_or_after(5.0))
            self.assertEqual(once.state, 'ended')
            once.close()

    def test_file_source_starts_at_board_position_and_follows_fast_forward(self):
        """验证录像识别可按看板当前进度起播，并在看板快进(version 变化)时跳到新位置。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clip.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (32, 24))
            for k in range(40):
                writer.write(np.full((24, 32, 3), k * 5, np.uint8))
            writer.release()
            state = {'kind': 'replay', 'video': 'x', 'positionS': 1.5, 'version': 1}
            source = FileSource(path, realtime=True, initial_s=1.5, sync=lambda: dict(state))
            try:
                got = source.frame_at_or_after(0.0, timeout=2.0, frame_min=1)
                self.assertIsNotNone(got)
                self.assertGreaterEqual(source.current_pos, 1.4)
                state.update(positionS=3.0, version=2)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and source.current_pos < 2.9:
                    time.sleep(0.05)
                self.assertGreaterEqual(source.current_pos, 2.9)
            finally:
                source.close()


class ControlTest(unittest.TestCase):
    """控制指令语义：人工跳过、复位、暂停／恢复、抓拍与清缓存。"""

    def test_manual_skip_completes_the_dropped_step(self):
        """验证按人工观察注入缺失工步后该轮判 PASS，注入的观察 provider 为 manual。"""
        station, recipe, binding, atoms, actions = setup('missing')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 10}, scripted(actions))
        # 夹具里缺的是蘸漆；在它的前置之后、依赖它的标记之前把它人工补进去。
        _, closed = feed(tracker, 30)
        self.assertEqual((tracker.state, closed), ('running', []))
        done = {o.get('fixtureCheckId') for o in actions}
        missing = next(c for card in recipe['cards'] for c in card['checks'] if c['id'] not in done)
        targets = binding['roles'][missing['targets']]
        if missing['requirement']['type'] == 'coverage':
            for target in targets:
                tracker.inject_manual(missing['id'], target=target, by='张工')
        else:
            tracker.inject_manual(missing['id'], units=missing['requirement'].get('count'), by='张工')
        _, closed = feed(tracker, 45, start=30.5)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]['judgment']['status'], 'PASS')
        manual = [o for o in closed[0]['observations'] if o['provider'] == 'manual']
        self.assertEqual(len(manual), len(targets) if missing['requirement']['type'] == 'coverage' else 1)
        self.assertTrue(all(o['check'] == missing['id'] for o in manual))

    def test_skip_needs_a_target_for_each_covered_position(self):
        """验证覆盖率类工步跳过时必须给合法目标：缺目标、给未知目标或给不存在的检查项都抛 ValueError。"""
        station, recipe, binding, atoms, actions = setup('normal')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 120}, scripted(actions))
        feed(tracker, 8)
        self.assertEqual(tracker.state, 'running')
        covered = next(c for card in recipe['cards'] for c in card['checks']
                       if c['requirement']['type'] == 'coverage' and len(binding['roles'][c['targets']]) > 1)
        with self.assertRaises(ValueError):
            tracker.inject_manual(covered['id'])
        with self.assertRaises(ValueError):
            tracker.inject_manual(covered['id'], target='not-a-target')
        with self.assertRaises(ValueError):
            tracker.inject_manual('no-such-check')

    def test_reset_discards_the_open_cycle(self):
        """验证复位丢弃未结束的轮、清空观察与人工注入且不写记录；之后可重新开轮。"""
        station, recipe, binding, atoms, actions = setup('normal')
        tracker = CycleTracker(recipe, binding, atoms, 'station40-camera',
                               {'mode': 'kernel_complete', 'idleTimeoutS': 10}, scripted(actions))
        feed(tracker, 20)
        self.assertEqual(tracker.state, 'running')
        self.assertIsNotNone(tracker.discard())
        self.assertEqual((tracker.state, tracker.observations, tracker.manual_obs), ('idle', [], []))
        self.assertIsNone(tracker.discard())
        _, closed = feed(tracker, 60, start=20.5)
        self.assertEqual(len(closed), 1)
        self.assertGreaterEqual(closed[0]['start'], 20)

    def test_runtime_control_commands(self):
        """验证暂停／恢复、清缓存、抓拍、人工跳过、复位与非法指令的返回值和副作用。"""
        station, recipe, binding, atoms, actions = setup('normal')
        station = {**station, 'cycle': {'mode': 'kernel_complete', 'idleTimeoutS': 120}}
        tmp = Path(tempfile.mkdtemp())
        try:
            store = CycleStore(tmp)
            hub = EventHub()
            published = []
            hub.publish = lambda e: published.append(e)
            rt = StationRuntime(station, recipe, binding, atoms, lambda: FakeSource(1), FakeFacts, store, hub,
                                observe=scripted(actions), preview=lambda *a: b'jpg', keyframe=lambda f: b'key')
            rt.tracker = CycleTracker(recipe, binding, atoms, 'station40-camera', station['cycle'],
                                      scripted(actions))
            rt.tracker.add(10.0, {})
            rt.tracker.state, rt.tracker.start = 'running', 5.0
            rt.source = FakeSource(1)
            rt.last_frame = np.zeros((8, 8, 3), np.uint8)
            self.assertTrue(rt.pause()['paused'])
            self.assertFalse(rt.resume()['paused'])
            self.assertEqual(rt.clear_cache(), {'cleared': 0})
            captured = rt.capture()
            self.assertTrue((store.station_dir(STATION) / captured['file']).exists())
            with self.assertRaises(ValueError):
                rt.control('walk-away')
            with self.assertRaises(ValueError):
                rt.skip({})
            covered = next(c for card in recipe['cards'] for c in card['checks']
                           if c['requirement']['type'] == 'coverage')
            rt.skip({'check': covered['id'], 'target': binding['roles'][covered['targets']][0], 'by': '张工'})
            self.assertEqual(len(rt.tracker.manual_obs), 1)
            rt.reset()
            self.assertEqual(rt.tracker.state, 'idle')
            self.assertIn('cycle_discarded', [e['type'] for e in published])
            rt.tracker.state, rt.tracker.start = 'idle', None
            self.assertIsNone(rt.reset()['cycle']['start'])
        finally:
            shutil.rmtree(tmp)


class CameraEventTest(unittest.TestCase):
    """相机断线与恢复都会作为事件发布。"""

    def test_camera_drop_and_recovery_are_published(self):
        """验证取帧中途失败时发 camera_lost、恢复后发 camera_restored，且顺序正确（假视频源模拟）。"""
        class FlakySource(FakeSource):
            def __init__(self, until):
                super().__init__(until)
                self.calls = 0

            def frame_at_or_after(self, t_min, timeout=1.0, frame_min=None):
                self.calls += 1
                if 3 <= self.calls < 5:
                    self.state, self.error = 'reconnecting', '相机断线'
                    return None
                self.state, self.error = 'streaming', None
                return super().frame_at_or_after(t_min, timeout, frame_min)

        station, recipe, binding, atoms, actions = setup('normal')
        tmp = Path(tempfile.mkdtemp())
        try:
            published = []
            hub = EventHub()
            hub.publish = lambda e: published.append(e)
            rt = StationRuntime({**station, 'cycle': {'mode': 'kernel_complete', 'idleTimeoutS': 120}},
                                recipe, binding, atoms, lambda: FlakySource(1.0), FakeFacts,
                                CycleStore(tmp), hub, observe=scripted(actions),
                                preview=lambda *a: None, keyframe=lambda f: None)
            rt.start()
            rt.thread.join(timeout=10)
            kinds = [e['type'] for e in published]
            self.assertIn('camera_lost', kinds)
            self.assertIn('camera_restored', kinds)
            self.assertLess(kinds.index('camera_lost'), kinds.index('camera_restored'))
        finally:
            shutil.rmtree(tmp)


class HubAndManagerTest(unittest.TestCase):
    """事件总线、边缘服务路由与运行时管理器的启停。"""

    def test_hub_delivers_and_drops_oldest_for_slow_listeners(self):
        """验证订阅队列满时丢掉最老的一条，最新状态仍能从 last_state 取到。"""
        async def scenario():
            hub = EventHub(size=2)
            entry = hub.subscribe()
            for n in range(3):
                hub.publish({'type': 'state', 'n': n})
            await asyncio.sleep(0.05)
            got = [entry[1].get_nowait()['n'] for _ in range(entry[1].qsize())]
            hub.unsubscribe(entry)
            return got, hub.last_state['n']
        got, last = asyncio.run(scenario())
        self.assertEqual((got, last), ([1, 2], 2))

    def test_edge_service_has_no_page_and_only_edge_routes(self):
        """验证边缘服务不提供看板页面与平台接口，只暴露 /api/edge 路由，空转时停止会返回 400。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_edge_app(data=Path(tmp))) as client:
                self.assertEqual(client.get('/').status_code, 404)
                self.assertEqual(client.get('/board.html').status_code, 404)
                self.assertEqual(client.get('/api/runs').status_code, 404)
                listed = client.get('/api/edge/stations').json()['stations']
                self.assertEqual(listed[0]['live']['state'], 'stopped')
                self.assertEqual(client.post(f'/api/edge/stations/{STATION}/live/stop').status_code, 400)

    def test_websocket_streams_the_same_events_as_sse(self):
        """验证 WebSocket 推给客户端的内容与 SSE 是同一份事件。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with tempfile.TemporaryDirectory() as tmp:
            app = create_edge_app(data=Path(tmp))
            with TestClient(app) as client:
                hub = app.state.live.hub(STATION)
                with client.websocket_connect(f'/api/edge/stations/{STATION}/ws') as ws:
                    hub.publish({'type': 'state', 't': 3.0, 'nodes': [], 'next': [], 'issues': []})
                    message = ws.receive_json()
                    self.assertEqual((message['type'], message['t']), ('state', 3.0))

    def test_manager_requires_idle_timeout_and_starts_runtime(self):
        """验证缺 idleTimeoutS 时拒绝启动；启动后状态为 running 并记一条 runtime_start，重复停止抛 ValueError。"""
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / 'configs'
            root = edge.tools.config.CONFIG_ROOT
            shutil.copytree(root / 'pushed' / 'stations', configs / 'pushed' / 'stations')
            shutil.copytree(root / 'pushed' / 'published' / 'recipes' / 'oil-tank',
                            configs / 'pushed' / 'published' / 'recipes' / 'oil-tank')
            shutil.copytree(root / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference',
                            configs / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference')
            store = CycleStore(Path(tmp) / 'stations')
            made = []

            class Dummy:
                thread = None

                def __init__(self, *args):
                    made.append(args)

                def start(self):
                    pass

                def stop(self):
                    pass

                def status(self):
                    return {'state': 'running'}

            manager = LiveManager(store, configs, Path(tmp) / 'stations', None, None, lambda: [],
                                  runtime_factory=lambda *a: Dummy(*a))
            station = stations.load(STATION, configs)
            stations.save({**station, 'cycle': {'mode': 'kernel_complete', 'idleTimeoutS': None}}, configs)
            with self.assertRaises(ValueError):
                manager.start(STATION)
            stations.save(station, configs)
            self.assertEqual(manager.start(STATION)['state'], 'running')
            self.assertEqual(store.deployments(STATION)[-1]['kind'], 'runtime_start')
            self.assertEqual(manager.status(STATION)['state'], 'running')
            manager.stop(STATION)
            self.assertEqual(manager.status(STATION)['state'], 'stopped')
            with self.assertRaises(ValueError):
                manager.stop(STATION)


class FakeRuntime:
    """不连真实相机与推理的运行时替身：记住暂停位，状态由测试断言。"""
    thread = None

    def __init__(self, *args):
        self.paused = False
        self.state = 'running'

    def start(self):
        pass

    def stop(self):
        pass

    def status(self):
        return {'state': self.state, 'paused': self.paused}

    def control(self, action, data=None):
        if action == 'pause':
            self.paused = True
        elif action == 'resume':
            self.paused = False
        return self.status()


def _manager_with_configs(tmp):
    """把 station40 的配置拷到临时目录，返回用 FakeRuntime 装配的 LiveManager 与数据存储。"""
    configs = Path(tmp) / 'configs'
    root = edge.tools.config.CONFIG_ROOT
    shutil.copytree(root / 'pushed' / 'stations', configs / 'pushed' / 'stations')
    shutil.copytree(root / 'pushed' / 'published' / 'recipes' / 'oil-tank',
                    configs / 'pushed' / 'published' / 'recipes' / 'oil-tank')
    shutil.copytree(root / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference',
                    configs / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference')
    store = CycleStore(Path(tmp) / 'stations')
    manager = LiveManager(store, configs, Path(tmp) / 'stations', None, None, lambda: [],
                          runtime_factory=lambda *a: FakeRuntime())
    return manager, store


class RestoreStateTest(unittest.TestCase):
    """服务重启后恢复上次的运行状态：持久化优先于 autostart，暂停位也复原。"""

    def test_restore_falls_back_to_autostart_when_no_persisted_state(self):
        """从没持久化记录时退回 autostart 默认项，恢复后落盘 running=true。"""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = _manager_with_configs(tmp)
            self.assertEqual(manager.restore([STATION]), [STATION])
            self.assertEqual(manager.status(STATION)['state'], 'running')
            self.assertEqual(runtime_state.desired(store, STATION), {'running': True, 'paused': False})

    def test_persisted_stop_overrides_autostart(self):
        """平台停过的工位（落了 running=false）重启后不会被 autostart 又拉起来。"""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = _manager_with_configs(tmp)
            runtime_state.set_running(store, STATION, False)
            self.assertEqual(manager.restore([STATION]), [])
            self.assertEqual(manager.status(STATION)['state'], 'stopped')

    def test_persisted_run_starts_without_autostart(self):
        """持久化说要跑的工位，即使不在 autostart 里也会被拉起。"""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = _manager_with_configs(tmp)
            runtime_state.set_running(store, STATION, True)
            self.assertEqual(manager.restore([]), [STATION])
            self.assertEqual(manager.status(STATION)['state'], 'running')

    def test_persisted_paused_is_restored(self):
        """暂停位随运行状态一起恢复：一启动就是暂停态，且落盘保留。"""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = _manager_with_configs(tmp)
            runtime_state.set_running(store, STATION, True, paused=True)
            manager.restore([])
            status = manager.status(STATION)
            self.assertEqual(status['state'], 'running')
            self.assertTrue(status['paused'])
            self.assertTrue(runtime_state.desired(store, STATION)['paused'])

    def test_graceful_shutdown_keeps_desired_running(self):
        """进程收尾 stop_all 不抹掉“在跑”的意图，显式 stop 才会落盘 stopped。"""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = _manager_with_configs(tmp)
            manager.start(STATION, '看板')
            manager.control(STATION, 'pause')
            manager.stop_all()      # 模拟服务关闭：只停线程，不动期望状态
            self.assertEqual(runtime_state.desired(store, STATION), {'running': True, 'paused': True})
            manager.restore([])     # 模拟重启：恢复运行 + 暂停
            status = manager.status(STATION)
            self.assertEqual(status['state'], 'running')
            self.assertTrue(status['paused'])

    def test_service_restores_state_across_restart(self):
        """端到端：通过 API 启动并暂停，关掉服务再用同一份数据拉起，看板读到的状态不变。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / 'configs'
            root = edge.tools.config.CONFIG_ROOT
            shutil.copytree(root / 'pushed' / 'stations', configs / 'pushed' / 'stations')
            shutil.copytree(root / 'pushed' / 'published' / 'recipes' / 'oil-tank',
                            configs / 'pushed' / 'published' / 'recipes' / 'oil-tank')
            shutil.copytree(root / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference',
                            configs / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference')
            data_root = Path(tmp) / 'data'
            store = CycleStore(data_root / 'stations')

            def make_live():
                return LiveManager(store, configs, data_root / 'stations', None, None, lambda: [],
                                   runtime_factory=lambda *a: FakeRuntime())

            # 第一次：默认不自动起，通过平台 API 启动并暂停
            with TestClient(create_edge_app(data=data_root, configs=configs, live=make_live())) as client:
                self.assertEqual(client.post(f'/api/edge/stations/{STATION}/live/start',
                                             json={'by': '看板'}).status_code, 200)
                paused = client.post(f'/api/edge/stations/{STATION}/control',
                                     json={'action': 'pause'}).json()
                self.assertTrue(paused['paused'])
            # 关闭触发 stop_all(persist=False)，期望状态保留在盘上
            self.assertEqual(runtime_state.desired(store, STATION), {'running': True, 'paused': True})
            # 第二次（模拟 Orin 重启）：自动恢复运行 + 暂停
            with TestClient(create_edge_app(data=data_root, configs=configs, live=make_live())) as client:
                status = client.get(f'/api/edge/stations/{STATION}/live').json()
                self.assertEqual(status['state'], 'running')
                self.assertTrue(status['paused'])


if __name__ == '__main__':
    unittest.main()
