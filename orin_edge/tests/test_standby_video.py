"""独立视频推流：识别运行时让出相机，识别不可用时接手；video_serve 状态探测。"""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import video_serve
from edge.reporting import standby_video
from edge.reporting.standby_video import StandbyVideo


class FakeWorker:
    started, stopped = [], []

    def __init__(self, station_id, *args):
        FakeWorker.started.append(station_id)
        self.station_id = station_id

    def stop(self):
        FakeWorker.stopped.append(self.station_id)


class StandbyVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        folder = self.tmp / 'pushed' / 'stations'
        folder.mkdir(parents=True)
        (folder / 'station40.json').write_text(json.dumps({
            'schemaVersion': 'sop.station.v1', 'id': 'station40', 'name': '40工位',
            'source': {'kind': 'rtsp', 'url': 'rtsp://10.0.0.2/live', 'credentials': 'HIK_S40'},
            'runtime': {'previewFps': 8, 'previewWidth': 960, 'reconnectS': 1},
        }), encoding='utf-8')
        FakeWorker.started, FakeWorker.stopped = [], []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_follows_recognition_runtime_state(self):
        active = {'value': False}
        with mock.patch.object(standby_video, '_Worker', FakeWorker):
            video = StandbyVideo(self.tmp, self.tmp / 'data', 'http://127.0.0.1:8766',
                                 active_check=lambda sid: active['value'], poll_s=0.05)
            video.start()
            try:
                time.sleep(0.2)
                self.assertEqual(FakeWorker.started, ['station40'])
                active['value'] = True
                time.sleep(0.2)
                self.assertEqual(FakeWorker.stopped, ['station40'])
                active['value'] = False
                time.sleep(0.2)
                self.assertEqual(FakeWorker.started, ['station40', 'station40'])
            finally:
                video.stop_all()

    def test_video_serve_checks_recognition_service_state(self):
        class Response:
            def __init__(self, state):
                self.state = state
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({'state': self.state}).encode('utf-8')

        check = video_serve.edge_active('http://127.0.0.1:8780')
        with mock.patch('urllib.request.urlopen', return_value=Response('running')):
            self.assertTrue(check('station40'))
        with mock.patch('urllib.request.urlopen', return_value=Response('stopped')):
            self.assertFalse(check('station40'))
        with mock.patch('urllib.request.urlopen', side_effect=OSError('down')):
            self.assertFalse(check('station40'))


if __name__ == '__main__':
    unittest.main()
