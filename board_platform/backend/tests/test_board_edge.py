"""看板接收 Orin 上报：令牌、状态、事件、画面、轮记录去重与关键帧。"""
import copy
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from board.records.cycles import CycleStore
from board.reporting.api import edge_router
from board.reporting.receiver import EdgeReceiver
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

    def test_receiver_never_commands_the_edge(self):
        self.assertFalse(hasattr(self.receiver, 'start'))
        self.assertFalse(hasattr(self.receiver, 'stop'))
        self.assertFalse(hasattr(self.receiver, 'reload'))
        self.assertIsNone(self.receiver.stop_all())


if __name__ == '__main__':
    unittest.main()
