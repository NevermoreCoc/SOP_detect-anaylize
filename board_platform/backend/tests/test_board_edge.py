"""看板接收 Orin 上报：令牌、状态、事件、画面、轮记录去重与关键帧。"""
import copy
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from board.api import board_router
from board.records.cycles import CycleStore
from board.reporting.api import edge_router
from board.reporting.receiver import MAX_JPEG_BYTES, MAX_LIVE_KEYFRAMES, EdgeReceiver
from board.station import display

STATION = 'station40'
FIXTURES = Path(__file__).parent / 'fixtures'   # 测试自带的参考工位：看板 config/stations 可被清空，测试不依赖它
JPEG = b'\xff\xd8test-jpeg\xff\xd9'


def cycle_record():
    return {
        'schemaVersion': 'sop.cycle.v1', 'id': 'station40-20261211-120000-ab12', 'station': STATION,
        'source': 'live', 'startedAt': '2026-12-11T12:00:00+08:00', 'kernelStatus': 'PASS', 'result': 'ok',
        'steps': [], 'issues': [], 'keyframes': {'install-seal': {'file': 'install-seal.jpg', 't': 1.0}},
    }


class EdgeReceiverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CycleStore(Path(self.tmp.name) / 'stations')
        self.receiver = EdgeReceiver(self.store, FIXTURES)
        app = FastAPI()
        app.include_router(edge_router(self.receiver, token='secret'))
        app.include_router(board_router(self.store, FIXTURES, live=self.receiver))

        @app.exception_handler(ValueError)
        async def bad_request(request, error):
            return JSONResponse({'error': str(error)}, status_code=400)

        @app.exception_handler(KeyError)
        async def not_found(request, error):
            return JSONResponse({'error': str(error)}, status_code=404)

        self.client = TestClient(app)
        self.auth = {'Authorization': 'Bearer secret'}

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_token_status_events_and_preview(self):
        response = self.client.post(f'/api/edge/stations/{STATION}/status', json={'state': 'running'})
        self.assertEqual(response.status_code, 401)
        response = self.client.post(f'/api/edge/stations/{STATION}/status', json={'state': 'running'}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['connection'], 'connected')
        response = self.client.post(f'/api/edge/stations/{STATION}/events',
                                    json={'type': 'state', 'state': 'running'}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.receiver.hub(STATION).last_state['station'], STATION)
        response = self.client.post(f'/api/edge/stations/{STATION}/preview.jpg', content=b'not-a-jpeg',
                                    headers={**self.auth, 'Content-Type': 'image/jpeg'})
        self.assertEqual(response.status_code, 400)
        response = self.client.post(f'/api/edge/stations/{STATION}/preview.jpg', content=JPEG,
                                    headers={**self.auth, 'Content-Type': 'image/jpeg'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.receiver.hub(STATION).jpeg, JPEG)

    def test_status_reply_carries_display_rotation(self):
        """心跳响应带回本机显示偏好里的旋转角度，Orin 据此先旋转画面再画框。"""
        display.save(self.store.station_dir(STATION), 180)
        response = self.client.post(f'/api/edge/stations/{STATION}/status',
                                    json={'state': 'running'}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['display'], {'rotation': 180})

    def test_status_keeps_accelerator(self):
        response = self.client.post(f'/api/edge/stations/{STATION}/status',
                                    json={'state': 'running', 'accelerator': 'NPU'}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.receiver.status(STATION)['accelerator'], 'NPU')

    def test_cycle_retry_keyframe_and_conflict(self):
        record = cycle_record()
        url = f'/api/edge/stations/{STATION}/cycles/{record["id"]}'
        first = self.client.post(url, json=record, headers=self.auth)
        self.assertEqual(first.status_code, 200, first.text)
        retry = self.client.post(url, json=record, headers=self.auth)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(len(self.store.cycles(STATION)), 1)
        frame_url = f'{url}/keyframes/install-seal.jpg'
        frame = self.client.post(frame_url, content=JPEG, headers={**self.auth, 'Content-Type': 'image/jpeg'})
        self.assertEqual(frame.status_code, 200, frame.text)
        self.assertEqual((self.store.keyframe_dir(STATION, record['id']) / 'install-seal.jpg').read_bytes(), JPEG)
        changed = copy.deepcopy(record)
        changed['result'] = 'ng'
        changed['kernelStatus'] = 'FAIL'
        conflict = self.client.post(url, json=changed, headers=self.auth)
        self.assertEqual(conflict.status_code, 400)
        self.assertEqual(len(self.store.cycles(STATION)), 1)

    def test_lost_contact_reports_last_status_and_age(self):
        """断连后给出最后一次状态和距今秒数，页面据此标出数据停在什么时候。"""
        now = [100.0]
        receiver = EdgeReceiver(self.store, FIXTURES, clock=lambda: now[0])
        self.assertIsNone(receiver.status(STATION)['lastContactAgeS'])
        receiver.ingest_status(STATION, {'state': 'running', 'paused': True})
        self.assertTrue(receiver.status(STATION)['paused'])
        now[0] += 20
        status = receiver.status(STATION)
        self.assertEqual((status['state'], status['lastContactAgeS']), ('disconnected', 20.0))
        self.assertEqual(status['lastStatus']['state'], 'running')

    def test_finished_cycle_is_not_replayed_to_new_pages(self):
        """轮结束或心跳说没有进行中的轮后，新打开的页面不再收到上一轮的步骤快照。"""
        hub = self.receiver.hub(STATION)
        state = {'type': 'state', 'nodes': [], 'issues': []}
        for event in ('cycle_closed', 'cycle_discarded', 'cycle_started'):
            self.receiver.ingest_event(STATION, state)
            self.assertIsNotNone(hub.last_state)
            self.receiver.ingest_event(STATION, {'type': event})
            self.assertIsNone(hub.last_state, event)
        self.receiver.ingest_event(STATION, state)
        self.receiver.ingest_status(STATION, {'state': 'running', 'cycle': {'state': 'running'}})
        self.assertIsNotNone(hub.last_state)
        self.receiver.ingest_status(STATION, {'state': 'running', 'cycle': {'state': 'idle'}})
        self.assertIsNone(hub.last_state)

    def post_live(self, cycle, name, t=1.0, data=JPEG, headers=None, station=STATION):
        return self.client.post(f'/api/edge/stations/{station}/live/{cycle}/keyframes/{name}',
                                params={} if t is None else {'t': t}, content=data,
                                headers={**self.auth, 'Content-Type': 'image/jpeg'} if headers is None else headers)

    def live(self):
        response = self.client.get(f'/api/board/stations/{STATION}/live')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['liveKeyframes']

    def get_live(self, cycle, name, station=STATION):
        return self.client.get(f'/api/board/stations/{station}/live/keyframes/{cycle}/{name}')

    def test_live_keyframe_is_served_and_never_written(self):
        self.assertIsNone(self.live())
        before = sorted(Path(self.tmp.name).rglob('*'))
        first = self.post_live('ab12-1', 'install-nuts__coupling-a.jpg', 12.5)
        self.assertEqual((first.status_code, first.json()), (200, {'accepted': True}), first.text)
        self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', 20, JPEG + b'2').status_code, 200)
        listed = self.live()
        self.assertEqual(listed['cycle'], 'ab12-1')
        self.assertEqual({k: set(f) for k, f in listed['frames'].items()},
                         {'install-nuts@coupling-a': {'t', 'v'}, 'step-1': {'t', 'v'}})
        self.assertEqual(listed['frames']['install-nuts@coupling-a']['t'], 12.5)
        image = self.get_live('ab12-1', 'install-nuts__coupling-a.jpg')
        self.assertEqual((image.status_code, image.content), (200, JPEG))
        self.assertEqual(image.headers['content-type'], 'image/jpeg')
        self.assertEqual(image.headers['cache-control'], 'private, max-age=3600')
        self.assertEqual(sorted(Path(self.tmp.name).rglob('*')), before)
        overview = self.client.get('/api/board/overview').json()
        self.assertNotIn('liveKeyframes', overview['stations'][0]['station']['live'])

    def test_new_cycle_replaces_the_previous_live_keyframes(self):
        self.post_live('ab12-1', 'step-1.jpg')
        self.post_live('ab12-1', 'step-2.jpg')
        old = self.live()['frames']['step-2']['v']
        self.post_live('ab12-2', 'step-1.jpg', 3.0, JPEG + b'new')
        self.assertEqual((self.live()['cycle'], list(self.live()['frames'])), ('ab12-2', ['step-1']))
        self.assertGreater(self.live()['frames']['step-1']['v'], old)
        self.assertEqual(self.get_live('ab12-1', 'step-1.jpg').status_code, 404)
        self.assertEqual(self.get_live('ab12-2', 'step-2.jpg').status_code, 404)
        self.assertEqual(self.get_live('ab12-2', 'step-1.jpg').content, JPEG + b'new')
        self.assertEqual(self.get_live('ab12-2', 'step-1.jpg', station='nowhere').status_code, 404)
        self.assertEqual(self.get_live('ab12-2', 'step-1.png').status_code, 400)
        # 上一轮迟到的图不能把本轮已收到的换掉
        self.assertEqual(self.receiver.ingest_live_keyframe(STATION, 'ab12-1', 'late.jpg', 9.0, JPEG), {'accepted': False})
        self.assertEqual((self.live()['cycle'], list(self.live()['frames'])), ('ab12-2', ['step-1']))

    def test_bad_live_keyframes_are_rejected(self):
        for name in ('step-1.png', '.jpg', '.hidden.jpg', 'step-1'):
            self.assertEqual(self.post_live('ab12-1', name).status_code, 400, name)
        for cycle in ('ab_12', 'ab.1', 'a' * 41, '轮-1', 'ab12-1%0A'):
            self.assertEqual(self.post_live(cycle, 'step-1.jpg').status_code, 400, cycle)
        for t in (None, '', 'abc', 'nan', 'inf', '-inf', -0.1):
            self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', t).status_code, 400, t)
        self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', data=b'not-a-jpeg').status_code, 400)
        self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', data=JPEG + b'0' * MAX_JPEG_BYTES).status_code, 413)
        self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', station='nowhere').status_code, 404)
        self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', headers={**self.auth, 'Content-Type': 'text/plain'})
                         .status_code, 415)
        for headers in ({'Content-Type': 'image/jpeg'},
                        {'Content-Type': 'image/jpeg', 'Authorization': 'Bearer wrong'}):
            self.assertEqual(self.post_live('ab12-1', 'step-1.jpg', headers=headers).status_code, 401)
        for name in ('../step-1.jpg', 'a/step-1.jpg'):
            with self.assertRaises(ValueError):
                self.receiver.ingest_live_keyframe(STATION, 'ab12-1', name, 1.0, JPEG)
        self.assertIsNone(self.live())

    def test_live_keyframes_are_capped_per_cycle(self):
        for i in range(MAX_LIVE_KEYFRAMES):
            self.receiver.ingest_live_keyframe(STATION, 'ab12-1', f'step-{i}.jpg', i, JPEG)
        self.assertEqual(self.post_live('ab12-1', 'one-more.jpg').status_code, 400)
        self.assertEqual(self.post_live('ab12-1', 'step-0.jpg', 9.0, JPEG + b'2').status_code, 200)
        self.assertEqual(self.get_live('ab12-1', 'step-0.jpg').content, JPEG + b'2')
        self.assertEqual(len(self.live()['frames']), MAX_LIVE_KEYFRAMES)
        self.assertEqual(self.post_live('ab12-2', 'one-more.jpg').status_code, 200)

    def test_live_keyframe_event_leaves_the_state_snapshot_alone(self):
        hub, seen = self.receiver.hub(STATION), []
        self.receiver.ingest_event(STATION, {'type': 'state', 'nodes': [], 'issues': []})
        state, publish = hub.last_state, hub.publish

        def record(event):
            # 发事件时不能还占着接收锁，否则页面和其他上报会被卡住
            worker = threading.Thread(target=self.receiver.live_keyframes, args=(STATION,), daemon=True)
            worker.start()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            seen.append(event)
            publish(event)
        hub.publish = record
        self.post_live('ab12-1', 'step-1__coupling-a.jpg', 4.0)
        self.post_live('ab12-1', 'step-1__coupling-a.jpg', 7.0)
        self.assertIs(hub.last_state, state)
        versions = [event.pop('v') for event in seen]
        self.assertTrue(all(isinstance(v, int) for v in versions))
        self.assertLess(versions[0], versions[1])
        self.assertEqual(seen, [{'type': 'keyframe', 'station': STATION, 'cycle': 'ab12-1',
                                 'key': 'step-1@coupling-a', 't': t} for t in (4.0, 7.0)])
        self.assertEqual(self.live()['frames']['step-1@coupling-a'], {'t': 7.0, 'v': versions[1]})

    def test_concurrent_live_keyframes_all_arrive_with_unique_versions(self):
        def upload(worker):
            for i in range(20):
                self.receiver.ingest_live_keyframe(STATION, 'ab12-1', f'step-{worker}-{i}.jpg', i, JPEG)
        workers = [threading.Thread(target=upload, args=(n,)) for n in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(20)
        frames = self.live()['frames']
        self.assertEqual((len(frames), len({f['v'] for f in frames.values()})), (160, 160))

    def test_receiver_never_commands_the_edge(self):
        self.assertFalse(hasattr(self.receiver, 'start'))
        self.assertFalse(hasattr(self.receiver, 'stop'))
        self.assertFalse(hasattr(self.receiver, 'reload'))
        self.assertIsNone(self.receiver.stop_all())


if __name__ == '__main__':
    unittest.main()
