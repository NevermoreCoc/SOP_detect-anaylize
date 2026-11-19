"""Live station runtime: cycle split, records, events and sources, on synthetic event streams and generated video.

Recognition is replaced by the platform's synthetic event stream (platform_api.simulate)
cut to the window asked for; the kernel judges as usual. Nothing here is recognition accuracy.
"""
import asyncio
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np

import sop_configs
from prototype_sop import platform_api
from prototype_sop.board import stations
from prototype_sop.board.cycles import CycleStore
from prototype_sop.board.live import CycleTracker, EventHub, LiveManager, StationRuntime
from prototype_sop.board.video_source import FileSource, choose_decoder, gst_pipeline

STATION = 'station40'


def setup(case='normal', offset=5.0):
    station = stations.load(STATION)
    recipe, binding = stations.published(station)
    atoms = sop_configs.load_library()['atoms']
    sim = platform_api.simulate(recipe, binding, case)['observations']
    # The fixture's idle evidence keeps the stream fully observed, so absence means "not done".
    shifted = [{**o, 'start_s': o['start_s'] + offset, 'end_s': o['end_s'] + offset} for o in sim]
    return station, recipe, binding, atoms, sorted(shifted, key=lambda o: o['start_s'])


def scripted(stream):
    """An observer reporting the scripted stream within [start, end], cut to the window like a live one."""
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
    return [o for o in stream if o.get('action')]


def feed(tracker, until, step=0.5, judge_every=1.0, start=0.0):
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
    def test_cycle_starts_at_first_action_and_ends_when_complete(self):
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

    def test_next_cycle_only_from_actions_after_the_previous_end(self):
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
    kind = 'file'

    def __init__(self, until, step=0.1):
        self.until, self.step, self.t, self.state, self.size = until, step, 0.0, 'streaming', (64, 48)

    def frame_at_or_after(self, t_min, timeout=1.0):
        self.t = max(self.t, t_min)
        if self.t > self.until:
            self.state = 'ended'
            return None
        found = (np.zeros((48, 64, 3), np.uint8), round(self.t, 3))
        self.t = round(self.t + self.step, 6)
        return found

    def describe(self):
        return {'kind': 'fake', 'state': self.state}

    def wall_time(self, t):
        return 1_800_000_000 + t

    def close(self):
        pass


class FakeFacts:
    def sample(self, frame, sample_t, t):
        return {'parts': {'source_time_s': sample_t, 'predictions': []}}

    def close(self):
        pass


class StationRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = CycleStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def runtime(self, case, until, cycle=None):
        station, recipe, binding, atoms, actions = setup(case)
        station = {**station, 'cycle': cycle or {'mode': 'kernel_complete', 'idleTimeoutS': 120}}
        hub = EventHub()
        published = []
        hub.publish = lambda e: published.append(e)
        rt = StationRuntime(station, recipe, binding, atoms, lambda: FakeSource(until), FakeFacts, self.store, hub,
                            observe=scripted(actions), preview=lambda *a: b'jpg', keyframe=lambda f: b'key')
        rt.start()
        rt.thread.join(timeout=60)
        return rt, published, actions

    def test_completed_cycle_is_recorded_with_keyframes(self):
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
        rt, _, actions = self.runtime('missing', 20)
        r = self.store.cycles(STATION, ('replay',))[0]
        self.assertEqual((r['endReason'], r['result']), ('window_end', 'ng'))


class SourceTest(unittest.TestCase):
    def test_pipeline_and_decoder_choice(self):
        p = gst_pipeline('rtsp://u:p@10.0.0.2:554/Streaming/Channels/101', 'h265')
        self.assertIn('rtph265depay ! h265parse ! nvv4l2decoder', p)
        self.assertIn('appsink drop=true max-buffers=1', p)
        self.assertIn('avdec_h264', gst_pipeline('rtsp://x', hardware=False))
        with self.assertRaises(ValueError):
            gst_pipeline('rtsp://x', 'mjpeg')
        self.assertEqual(choose_decoder({}, True, True), 'gstreamer-nv')
        self.assertEqual(choose_decoder({}, True, False), 'ffmpeg')
        self.assertEqual(choose_decoder({'decoder': 'ffmpeg'}, True, True), 'ffmpeg')
        with self.assertRaises(ValueError):
            choose_decoder({'decoder': 'gstreamer-nv'}, False, True)

    def test_file_source_loops_with_a_continuous_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'clip.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (32, 24))
            for k in range(10):
                writer.write(np.full((24, 32, 3), k * 20, np.uint8))
            writer.release()
            source = FileSource(path, realtime=False)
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


class HubAndManagerTest(unittest.TestCase):
    def test_hub_delivers_and_drops_oldest_for_slow_listeners(self):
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

    def test_edge_service_serves_board_only(self):
        from fastapi.testclient import TestClient
        from prototype_sop.board.serve import create_edge_app
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_edge_app(data=Path(tmp))) as client:
                self.assertEqual(client.get('/', follow_redirects=False).headers['location'], '/board.html')
                self.assertIn('board.bundle.js', client.get('/board.html').text)
                self.assertEqual(client.get('/index.html').status_code, 404)
                self.assertEqual(client.get('/api/runs').status_code, 404)
                listed = client.get('/api/board/stations').json()['stations']
                self.assertEqual(listed[0]['live']['state'], 'stopped')
                self.assertEqual(client.post(f'/api/board/stations/{STATION}/live/stop').status_code, 400)

    def test_manager_requires_idle_timeout_and_starts_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            configs = Path(tmp) / 'configs'
            root = sop_configs.CONFIG_ROOT
            shutil.copytree(root / 'stations', configs / 'stations')
            shutil.copytree(root / 'recipes' / 'oil-tank', configs / 'recipes' / 'oil-tank')
            shutil.copytree(root / 'bindings' / 'oil-tank-station40-reference',
                            configs / 'bindings' / 'oil-tank-station40-reference')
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


if __name__ == '__main__':
    unittest.main()
