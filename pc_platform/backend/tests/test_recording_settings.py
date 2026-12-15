"""录像设置与录像收件箱接口：档位、校验、保存进工位配置、拉取参数、登记用途、按轮建运行。

不连 Orin：拉取用替身记录参数；收件箱里的录像是合成字节，轮记录是合成数据。
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import app.configs
from app.station import recording, stations
from app.video import edge_recordings

STATION = 'station40'


class PresetTest(unittest.TestCase):
    def test_presets_pass_validation_and_standard_is_default(self):
        for preset in recording.PRESETS.values():
            fields = {k: v for k, v in preset.items() if k != 'label'}
            self.assertEqual(recording.recording_errors({'enabled': True, **fields}), [])
        self.assertEqual(recording.DEFAULT_PRESET, 'standard')
        standard = recording.PRESETS['standard']
        self.assertEqual((standard['fps'], standard['width'], standard['bitrateKbps'], standard['quotaGB']),
                         (10, 1224, 4000, 20))

    def test_gb_per_hour(self):
        self.assertAlmostEqual(recording.gb_per_hour(4000), 1.676, places=2)

    def test_bad_values_rejected(self):
        for bad in ({'enabled': 'yes'}, {'fps': 0}, {'bitrateKbps': 1.5}, {'width': 1225}, {'segmentS': 3},
                    {'backend': 'x'}, {'surprise': 1}):
            with self.subTest(bad=bad):
                self.assertTrue(recording.recording_errors(bad))

    def test_published_station_has_recording_and_is_valid(self):
        station = stations.load(STATION)
        self.assertTrue(station['recording']['enabled'])
        self.assertEqual(stations.errors(station), [])


class RecordingApiTest(unittest.TestCase):
    def setUp(self):
        from app.api import create_app
        from app.storage import Store
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        for kind in ('stations', 'recipes', 'bindings'):
            shutil.copytree(app.configs.CONFIG_ROOT / kind, self.configs / kind)
        self.registry = self.tmp / 'video_registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.store = Store(self.tmp / 'data')
        self.app = create_app(self.store, registry=self.registry, configs=self.configs, start_worker=False,
                              edges={STATION: 'http://127.0.0.1:8780'}, edge_token='secret', lineage_files=None)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def inbox_segment(self):
        """在收件箱里放一段合成录像，覆盖一轮 ng（录像内 12~70 秒）。"""
        folder = self.store.root / 'recordings_inbox' / STATION
        folder.mkdir(parents=True)
        import cv2
        import numpy as np
        writer = cv2.VideoWriter(str(folder / 'station40_seg.mkv'), cv2.CAP_FFMPEG, cv2.VideoWriter_fourcc(*'mp4v'),
                                 10.0, (64, 48))
        for n in range(800):                       # 80 秒的纯色合成画面
            writer.write(np.full((48, 64, 3), n % 255, np.uint8))
        writer.release()
        edge_recordings.append_manifest(folder, {
            'type': 'segment', 'station': STATION, 'edge': 'http://127.0.0.1:8780', 'file': 'station40_seg.mkv',
            'frames': 'station40_seg.frames.csv', 'sha256': 'x', 'bytes': 900, 'start': 's', 'end': 'e',
            'cycles': [{'id': 'c1', 'result': 'ng', 'videoWindow': [12.0, 70.0]}]})

    def test_settings_endpoint_lists_presets_and_pull_defaults(self):
        data = self.client.get('/api/recordings/settings').json()
        self.assertEqual(data['default'], 'standard')
        self.assertEqual([p['id'] for p in data['presets']], ['standard', 'compact', 'hd'])
        self.assertEqual(data['pull'], {'results': ['ng', 'review'], 'okFraction': 0.1, 'marginS': 5})

    def test_save_recording_into_station_config(self):
        response = self.client.put(f'/api/stations/{STATION}/recording',
                                   json={'enabled': True, 'fps': 5, 'width': None, 'bitrateKbps': 1500, 'quotaGB': 50})
        self.assertEqual(response.status_code, 200, response.text)
        saved = stations.load(STATION, self.configs)['recording']
        self.assertEqual(saved, {'enabled': True, 'fps': 5, 'width': None, 'bitrateKbps': 1500, 'quotaGB': 50})
        self.assertEqual(response.json()['errors'], [])
        row = next(r for r in self.client.get('/api/stations').json()['stations'] if r['id'] == STATION)
        self.assertEqual(row['recording']['fps'], 5)
        bad = self.client.put(f'/api/stations/{STATION}/recording', json={'enabled': True, 'width': 1001})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(stations.load(STATION, self.configs)['recording']['fps'], 5)

    def test_pull_uses_station_edge_token_and_defaults(self):
        with mock.patch.object(edge_recordings, 'pull', return_value={'pulled': []}) as pull:
            response = self.client.post('/api/recordings/pull', json={'station': STATION,
                                                                       'since': '2026-12-15T08:00:00+08:00'})
        self.assertEqual(response.status_code, 200, response.text)
        args = pull.call_args.args
        self.assertEqual(args[0], 'http://127.0.0.1:8780')
        self.assertEqual(args[2], {'results': ['ng', 'review'], 'okFraction': 0.1})
        self.assertEqual(args[3], 5)
        self.assertIsNotNone(args[4])
        self.assertEqual(args[6], 'secret')

    def test_register_then_create_run_for_a_cycle(self):
        self.inbox_segment()
        listed = self.client.get('/api/recordings/inbox', params={'station': STATION}).json()['segments']
        self.assertEqual(listed[0]['registered'], None)
        early = self.client.post('/api/recordings/run', json={'station': STATION, 'file': 'station40_seg.mkv',
                                                               'cycle': 'c1'})
        self.assertEqual(early.status_code, 400)
        no_purpose = self.client.post('/api/recordings/register', json={'station': STATION,
                                                                         'file': 'station40_seg.mkv', 'by': '标注员'})
        self.assertEqual(no_purpose.status_code, 400)
        registered = self.client.post('/api/recordings/register', json={
            'station': STATION, 'file': 'station40_seg.mkv', 'purpose': 'training', 'by': '标注员'})
        self.assertEqual(registered.status_code, 200, registered.text)
        entry = registered.json()
        self.assertEqual(entry['source'], 'station40-camera')
        self.assertEqual(json.loads(self.registry.read_text(encoding='utf-8'))['videos'][0]['purpose'], 'training')
        run = self.client.post('/api/recordings/run', json={'station': STATION, 'file': 'station40_seg.mkv',
                                                             'cycle': 'c1'})
        self.assertEqual(run.status_code, 200, run.text)
        created = self.store.read_run(run.json()['id'])
        self.assertEqual(created['window'], {'start_s': 12.0, 'end_s': 70.0})
        self.assertEqual(created['video']['sha256'], entry['sha256'])

    def test_orin_listing_needs_edge_address(self):
        response = self.client.get('/api/recordings/orin', params={'station': 'nope'})
        self.assertEqual(response.status_code, 404)


if __name__ == '__main__':
    unittest.main()
