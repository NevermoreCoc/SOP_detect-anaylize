"""看板数据层：工位配置、轮记录接收、统计与页面接口。

看板不判定：这里的轮记录都是直接构造的上报内容，不是识别结果。
"""
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

from board.core import config as core_config
from board.records import cycles, stats
from board.records.cycles import CycleStore
from board.station import deploy, stations

STATION = 'station40'
STARTED = '2026-11-19T08:30:00+08:00'
FIXTURES = Path(__file__).parent / 'fixtures'   # 测试自带的参考工位：看板 config/stations 可被清空，测试不依赖它


def station():
    return stations.load(STATION, FIXTURES)


def cycle_record(result='ok', source='live', started_at=STARTED, steps=None, issues=(), cid=None):
    deploy = station()['deploy']
    return {
        'schemaVersion': cycles.SCHEMA, 'id': cid or f'{STATION}-20261119-083000-0001', 'station': STATION,
        'source': source, 'startedAt': started_at, 'durationS': 60.0,
        'recipe': deploy['recipe'], 'binding': deploy['binding'],
        'kernelStatus': {'ok': 'PASS', 'ng': 'FAIL', 'review': 'INDETERMINATE'}[result], 'result': result,
        'steps': steps if steps is not None else [
            {'check': 'install-seal', 'target': None, 'name': '安装密封圈', 'status': 'complete', 'outcome': 'done',
             'startS': 1.0, 'completedS': 6.0, 'durationS': 5.0, 'standardS': None}],
        'issues': list(issues), 'order': None, 'endReason': 'complete', 'keyframes': {},
    }


class StationTest(unittest.TestCase):
    def test_reference_station_is_valid(self):
        self.assertEqual(stations.errors(station()), [])

    def test_rtsp_rules(self):
        station_doc = copy.deepcopy(station())
        station_doc['source'] = {'kind': 'rtsp', 'url': 'rtsp://admin:secret@10.0.0.2:554/Streaming/Channels/101'}
        self.assertTrue(any('不能直接写密码' in e for e in stations.errors(station_doc)))
        station_doc['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101'}
        self.assertTrue(any('credentials' in e for e in stations.errors(station_doc)))
        station_doc['source']['credentials'] = 'HIK_S40'
        self.assertEqual(stations.errors(station_doc), [])

    def test_bad_runtime_cycle_and_trust(self):
        station_doc = copy.deepcopy(station())
        station_doc['runtime'] = {'sampleIntervalS': 0, 'device': 'tpu', 'engines': {'nope': 'x.engine'}}
        station_doc['cycle'] = {'mode': 'kernel_complete', 'idleTimeoutS': -1}
        station_doc['developmentTrust'] = ['no-such-check']
        problems = ' '.join(stations.errors(station_doc))
        for text in ('sampleIntervalS', 'device', 'nope', 'idleTimeoutS', 'no-such-check'):
            self.assertIn(text, problems)

    def test_camera_sources_match_orin(self):
        """下发来的相机源要和 Orin 的校验口径一致：mvs（MVS SDK）与 usb（UVC）都要放行。"""
        station_doc = copy.deepcopy(station())
        station_doc['source'] = {'kind': 'mvs', 'serial': 'DA9810489',
                                 'exposureAuto': 'continuous', 'gainAuto': 'continuous'}
        self.assertEqual(stations.errors(station_doc), [])
        station_doc['source'] = {'kind': 'usb', 'device': 0, 'width': 1280, 'height': 720, 'fps': 30, 'fourcc': 'MJPG'}
        self.assertEqual(stations.errors(station_doc), [])
        station_doc['source'] = {'kind': 'mvs', 'exposureAuto': 'always'}
        self.assertTrue(any('exposureAuto' in e for e in stations.errors(station_doc)))
        station_doc['source'] = {'kind': 'usb', 'device': -1}
        self.assertTrue(any('device' in e for e in stations.errors(station_doc)))

    def test_shift_lookup_handles_overnight(self):
        station = {'shifts': [{'name': '白班', 'start': '08:00', 'end': '20:00'},
                              {'name': '夜班', 'start': '20:00', 'end': '08:00'}]}
        self.assertEqual(stations.shift_of(station, '08:00'), '白班')
        self.assertEqual(stations.shift_of(station, '23:10'), '夜班')
        self.assertEqual(stations.shift_of(station, '03:00'), '夜班')
        self.assertIsNone(stations.shift_of({}, '03:00'))


class CycleRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = CycleStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_ingest_once_and_identical_retry_is_harmless(self):
        record = cycle_record()
        self.assertEqual(self.store.ingest(record), record)
        self.assertEqual(self.store.ingest(record), record)
        self.assertEqual(len(self.store.cycles(STATION)), 1)
        changed = copy.deepcopy(record)
        changed['result'] = 'ng'
        changed['kernelStatus'] = 'FAIL'
        with self.assertRaises(ValueError):
            self.store.ingest(changed)

    def test_only_live_and_replay_are_accepted(self):
        with self.assertRaises(ValueError):
            self.store.append(cycle_record(source='synthetic'))
        with self.assertRaises(ValueError):
            self.store.append({**cycle_record(), 'result': 'ng'})

    def test_sources_filter_and_effective_result(self):
        self.store.append(cycle_record('ok', 'live'))
        self.store.append(cycle_record('ng', 'replay', '2026-11-19T09:00:00+08:00', cid=f'{STATION}-x-2'))
        self.assertEqual(len(self.store.cycles(STATION, ('live',))), 1)
        shown = cycles.with_result(self.store.cycles(STATION))
        self.assertEqual([r['effective'] for r in shown], ['ok', 'ng'])

    def test_keyframe_dir_rejects_other_station_ids(self):
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, 'station41-20261119-000000-abcd')
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, f'{STATION}-../x')


def fake(effective, steps=(), started='2026-11-19T08:00:00+08:00', duration=60.0, shift=None, issues=()):
    return {'id': f'c-{started}', 'startedAt': started, 'durationS': duration, 'effective': effective,
            'shift': shift, 'endReason': 'complete', 'source': 'live', 'issues': list(issues),
            'steps': [{'check': c, 'target': None, 'name': c, 'outcome': o, 'durationS': d, 'standardS': std}
                      for c, o, d, std in steps]}


class StatsTest(unittest.TestCase):
    def test_compliance_is_per_cycle_and_skips_pending(self):
        records = [fake('ok'), fake('ok'), fake('ng'), fake('review'), fake('ok')]
        totals = stats.counts(records)
        self.assertEqual((totals['ok'], totals['ng'], totals['pending']), (3, 1, 1))
        self.assertEqual(totals['compliance'], 0.75)
        self.assertIsNone(stats.counts([fake('review')])['compliance'])

    def test_ranking_durations_and_trend(self):
        records = [
            fake('ok', [('a', 'done', 10.0, 12), ('b', 'done', 5.0, None)], '2026-11-19T08:00:00+08:00'),
            fake('ng', [('a', 'done', 14.0, 12), ('b', 'failed', None, None)], '2026-11-19T09:10:00+08:00',
                 issues=[{'type': 'missing_step'}]),
            fake('ng', [('a', 'uncertain', None, 12), ('b', 'failed', None, None)], '2026-11-20T08:00:00+08:00',
                 issues=[{'type': 'missing_step'}, {'type': 'wrong_order'}]),
        ]
        s = stats.summarize(records, 'day')
        self.assertEqual([e['check'] for e in s['stepRanking']], ['b', 'a'])
        self.assertEqual((s['stepRanking'][0]['failed'], s['stepRanking'][1]['uncertain']), (2, 1))
        a = next(d for d in s['stepDurations'] if d['check'] == 'a')
        self.assertEqual((a['n'], a['median'], a['overStandard']), (2, 12.0, 1))
        self.assertIsNone(next(d for d in s['stepDurations'] if d['check'] == 'b')['overStandard'])
        self.assertEqual([t['bucket'] for t in s['trend']], ['2026-11-19', '2026-11-20'])
        self.assertEqual(s['issueTypes'][0], {'type': 'missing_step', 'count': 2})
        hourly = stats.summarize(records, 'hour')
        self.assertEqual(len(hourly['trend']), 3)
        with self.assertRaises(ValueError):
            stats.summarize(records, 'week')

    def test_select_by_time_result_and_failed_step(self):
        records = [fake('ok', [('a', 'done', 1.0, None)], '2026-11-19T08:00:00+08:00'),
                   fake('ng', [('a', 'failed', None, None)], '2026-11-19T10:00:00+08:00')]
        self.assertEqual(len(stats.select(records, '2026-11-19T09:00:00+08:00')), 1)
        self.assertEqual(len(stats.select(records, '2026-11-19T01:00:00.000Z')), 1)
        with self.assertRaises(ValueError):
            stats.select(records, 'yesterday')
        self.assertEqual(len(stats.select(records, end='2026-11-19T09:00:00+08:00')), 1)
        self.assertEqual(len(stats.select(records, results=('ng',))), 1)
        self.assertEqual(len(stats.select(records, check='a')), 1)


class ReceiveConfigTest(unittest.TestCase):
    """PC 下发工位：写已发布版本、建/更新工位；同版本同内容可重试，不同内容拒收。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        recipe = core_config.load('recipes', 'oil-tank', 6, core_config.CONFIG_ROOT)
        binding = core_config.load('bindings', 'oil-tank-station40-reference', 3, core_config.CONFIG_ROOT)
        template = {k: v for k, v in station().items() if k != 'deploy'}
        self.body = {'recipe': recipe, 'binding': binding, 'station': template, 'by': '工艺A', 'note': '换型'}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_creates_the_station_from_the_pc_bundle(self):
        received = deploy.receive(STATION, self.body, self.configs)
        self.assertTrue(received['created'])
        self.assertEqual(stations.list_ids(self.configs), [STATION])
        saved = stations.load(STATION, self.configs)
        self.assertEqual(saved['deploy'], {'recipe': {'id': 'oil-tank', 'version': 6},
                                           'binding': {'id': 'oil-tank-station40-reference', 'version': 3}})
        self.assertEqual(stations.errors(saved, self.configs), [])
        self.assertEqual([w['written'] for w in received['written']], [True, True])

    def test_same_content_can_be_retried_but_a_changed_version_is_refused(self):
        deploy.receive(STATION, self.body, self.configs)
        again = deploy.receive(STATION, self.body, self.configs)
        self.assertEqual([w['written'] for w in again['written']], [False, False])
        changed = copy.deepcopy(self.body)
        changed['recipe']['title'] = '改过的标题'
        with self.assertRaises(ValueError):
            deploy.receive(STATION, changed, self.configs)

    def test_accepts_an_mvs_camera_template(self):
        """PC 把工位源配成 mvs（USB3 Vision 工业相机）时，看板不能把它拒在下发之外。"""
        body = copy.deepcopy(self.body)
        body['station']['source'] = {'kind': 'mvs', 'serial': 'DA9810489',
                                     'exposureAuto': 'continuous', 'gainAuto': 'continuous'}
        received = deploy.receive(STATION, body, self.configs)
        self.assertTrue(received['created'])
        self.assertEqual(stations.load(STATION, self.configs)['source']['kind'], 'mvs')

    def test_existing_station_source_is_updated_by_push(self):
        deploy.receive(STATION, self.body, self.configs)
        body = copy.deepcopy(self.body)
        body['station']['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101',
                                     'credentials': 'HIK_S40'}
        deploy.receive(STATION, body, self.configs)
        self.assertEqual(stations.load(STATION, self.configs)['source']['kind'], 'rtsp')

    def test_new_station_needs_an_operator_and_a_video_source(self):
        with self.assertRaises(ValueError):
            deploy.receive(STATION, {**self.body, 'by': ''}, self.configs)
        with self.assertRaises(ValueError):
            deploy.receive(STATION, {**self.body, 'station': {}}, self.configs)
        self.assertEqual(stations.list_ids(self.configs), [])

    def test_route_accepts_the_bundle_and_reports_bad_requests(self):
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from board.api import board_router
        app = FastAPI()

        @app.exception_handler(ValueError)
        async def bad(request, error):
            return JSONResponse({'error': str(error)}, status_code=400)

        app.include_router(board_router(CycleStore(self.tmp / 'cycles'), self.configs))
        with TestClient(app) as client:
            response = client.post(f'/api/board/stations/{STATION}/config', json=self.body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['station']['deploy']['recipe']['version'], 6)
            bad = client.post(f'/api/board/stations/{STATION}/config', json={**self.body, 'by': ''})
            self.assertEqual(bad.status_code, 400)


class BoardApiTest(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from board.api import board_router
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = core_config.CONFIG_ROOT
        shutil.copytree(FIXTURES / 'stations', self.configs / 'stations')
        shutil.copytree(root / 'recipes' / 'oil-tank', self.configs / 'recipes' / 'oil-tank')
        shutil.copytree(root / 'bindings' / 'oil-tank-station40-reference',
                        self.configs / 'bindings' / 'oil-tank-station40-reference')
        self.store = CycleStore(self.tmp / 'stations')
        app = FastAPI()

        @app.exception_handler(ValueError)
        async def bad(request, error):
            return JSONResponse({'error': str(error)}, status_code=400)

        @app.exception_handler(KeyError)
        async def missing(request, error):
            return JSONResponse({'error': str(error)}, status_code=404)

        app.include_router(board_router(self.store, self.configs))
        self.client = TestClient(app)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_config_points_at_engineering_console(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from board.api import board_router
        self.assertEqual(self.client.get('/api/board/config').json(), {'pcUrl': 'http://testserver:8767'})
        app = FastAPI()
        app.include_router(board_router(self.store, self.configs, pc_url='http://10.0.0.5:9000'))
        with TestClient(app) as client:
            self.assertEqual(client.get('/api/board/config').json(), {'pcUrl': 'http://10.0.0.5:9000'})

    def test_stations_cycles_summary_and_overview(self):
        listed = self.client.get('/api/board/stations').json()['stations']
        self.assertEqual([s['id'] for s in listed], [STATION])
        self.assertEqual(listed[0]['errors'], [])
        self.assertEqual(listed[0]['steps'][0], {'check': 'install-couplings', 'target': None,
                                                 'name': '1＋2a 安装接头组件'})
        self.store.append(cycle_record('ok', 'live'))
        self.store.append(cycle_record('ng', 'live', '2026-11-19T09:30:00+08:00',
                                       cid=f'{STATION}-20261119-093000-0002'))
        summary = self.client.get(f'/api/board/stations/{STATION}/summary').json()
        self.assertEqual((summary['totals']['cycles'], summary['totals']['ok'], summary['totals']['ng']), (2, 1, 1))
        page = self.client.get(f'/api/board/stations/{STATION}/cycles?results=ng&limit=5').json()
        self.assertEqual([c['effective'] for c in page['cycles']], ['ng'])
        one = self.client.get(f"/api/board/stations/{STATION}/cycles/{page['cycles'][0]['id']}").json()
        self.assertEqual(one['effective'], 'ng')
        overview = self.client.get('/api/board/overview').json()['stations']
        self.assertEqual(overview[0]['totals']['cycles'], 2)
        self.assertEqual(self.client.get('/api/board/stations/station40/summary?sources=bogus').status_code, 400)
        self.assertEqual(self.client.get('/api/board/stations/nope').status_code, 404)

    def test_display_rotation_is_saved_per_station(self):
        station = self.client.get(f'/api/board/stations/{STATION}').json()
        self.assertEqual(station['display'], {'rotation': 0})
        response = self.client.post(f'/api/board/stations/{STATION}/display', json={'rotation': 90})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'rotation': 90})
        self.assertEqual(self.client.get(f'/api/board/stations/{STATION}').json()['display'], {'rotation': 90})
        saved = self.tmp / 'stations' / STATION / 'display.json'
        self.assertTrue(saved.exists())
        bad = self.client.post(f'/api/board/stations/{STATION}/display', json={'rotation': 45})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get(f'/api/board/stations/{STATION}').json()['display'], {'rotation': 90})
        self.assertEqual(self.client.post('/api/board/stations/nope/display', json={'rotation': 90}).status_code, 404)

    def test_live_preview_falls_back_to_local_source_when_orin_is_offline(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from board.api import board_router
        from board.reporting.receiver import EdgeReceiver

        class FakeLocal:
            def __init__(self):
                self.calls = []
            def ensure(self, station_id, station, active, pc_url=None):
                self.calls.append(active)
                return {'mode': 'local', 'available': True, 'state': 'streaming'} if active else \
                    {'mode': 'none', 'available': False}
            def frame(self, station_id):
                return b'\xff\xd8local\xff\xd9', 1

        receiver = EdgeReceiver(self.store, self.configs)
        fake = FakeLocal()
        app = FastAPI()
        app.include_router(board_router(self.store, self.configs, live=receiver, local_video=fake))
        with TestClient(app) as client:
            status = client.get(f'/api/board/stations/{STATION}/live').json()
            self.assertEqual(status['video']['mode'], 'local')
            self.assertTrue(status['video']['available'])
            response = client.get(f'/api/board/stations/{STATION}/preview.jpg')
            self.assertEqual(response.content, b'\xff\xd8local\xff\xd9')
            receiver.ingest_status(STATION, {'state': 'running'})
            receiver.ingest_preview(STATION, b'\xff\xd8edge\xff\xd9')
            status = client.get(f'/api/board/stations/{STATION}/live').json()
            self.assertEqual(status['video'], {'mode': 'edge', 'available': True})
            self.assertEqual(fake.calls[-1], False)

    def test_live_mode_never_shows_replay_recording(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from board.api import board_router
        from board.reporting.receiver import EdgeReceiver

        class FakeLocal:
            def __init__(self):
                self.calls = []
            def ensure(self, station_id, station, active, pc_url=None):
                self.calls.append(active)
                return {'mode': 'local', 'available': True} if active else {'mode': 'none', 'available': False}
            def frame(self, station_id):
                return b'\xff\xd8replay\xff\xd9', 1

        receiver = EdgeReceiver(self.store, self.configs)
        fake = FakeLocal()
        app = FastAPI()
        app.include_router(board_router(self.store, self.configs, live=receiver, local_video=fake))
        with TestClient(app) as client:
            # 工位配置是录像源，但当前查看“实时”：Orin 在放录像也不能显示，本地录像也不回退
            receiver.ingest_status(STATION, {'state': 'running', 'recordSource': 'replay'})
            receiver.ingest_preview(STATION, b'\xff\xd8edge-replay\xff\xd9')
            live = client.get(f'/api/board/stations/{STATION}/live?mode=live').json()
            self.assertEqual(live['video'], {'mode': 'none', 'available': False})
            self.assertEqual(live['videoKind'], 'live')
            self.assertNotEqual(client.get(f'/api/board/stations/{STATION}/preview.jpg?mode=live').status_code, 200)
            self.assertFalse(fake.calls[-1])
            # 切到录像回放才允许显示录像
            replay = client.get(f'/api/board/stations/{STATION}/live?mode=replay').json()
            self.assertEqual(replay['video'], {'mode': 'edge', 'available': True})

    def test_video_upload_and_standby_video_display(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from board.api import board_router
        from board.reporting.receiver import EdgeReceiver

        receiver = EdgeReceiver(self.store, self.configs)
        app = FastAPI()
        app.include_router(board_router(self.store, self.configs, live=receiver))
        with TestClient(app) as client:
            sha = 'a' * 64
            self.assertEqual(client.head(f'/api/board/videos/{sha}').status_code, 404)
            upload = client.post(f'/api/board/videos/{sha}', content=b'video-bytes')
            self.assertEqual(upload.status_code, 200)
            self.assertEqual(upload.json()['bytes'], len(b'video-bytes'))
            self.assertEqual(client.head(f'/api/board/videos/{sha}').status_code, 200)
            receiver.ingest_status(STATION, {'state': 'stopped'})
            receiver.ingest_video(STATION, b'\xff\xd8standby\xff\xd9')
            status = client.get(f'/api/board/stations/{STATION}/live?mode=live').json()
            self.assertEqual(status['video'], {'mode': 'edge-standby', 'available': True})
            response = client.get(f'/api/board/stations/{STATION}/preview.jpg?mode=live')
            self.assertEqual(response.content, b'\xff\xd8standby\xff\xd9')

    def test_replay_playback_tracks_position_and_fast_forward(self):
        from board.station.playback import PlaybackStore
        from board.station import stations

        class Clock:
            now = 100.0
            def __call__(self):
                return self.now

        clock = Clock()
        store = PlaybackStore(self.configs, Path(self.configs).parent / 'platform_data', clock=clock, wall=lambda: 0.0)
        station = stations.load(STATION, self.configs)
        first = store.state(STATION, station)
        self.assertEqual(first['kind'], 'replay')
        self.assertEqual(first['positionS'], 0.0)
        clock.now += 5.0
        self.assertAlmostEqual(store.state(STATION, station)['positionS'], 5.0, places=3)
        moved = store.seek(STATION, station, delta=30.0)
        self.assertGreater(moved['version'], first['version'])
        self.assertAlmostEqual(moved['positionS'], 35.0, places=3)
        store.touch(STATION, 12.0, 120.0)
        clock.now += 2.0
        self.assertAlmostEqual(store.state(STATION, station)['positionS'], 14.0, places=3)

    def test_no_review_or_synthetic_routes(self):
        cid = cycle_record()['id']
        self.store.append(cycle_record())
        self.assertIn(self.client.post(f'/api/board/stations/{STATION}/cycles/{cid}/reviews',
                                       json={'verdict': 'ok', 'by': '质检A'}).status_code, (404, 405))
        self.assertIn(self.client.post(f'/api/board/stations/{STATION}/synthetic',
                                       json={'count': 1}).status_code, (404, 405))
        self.assertIn(self.client.put(f'/api/board/stations/{STATION}/deploy',
                                      json={'recipe': {'id': 'oil-tank', 'version': 5},
                                            'binding': {'id': 'oil-tank-station40-reference', 'version': 3},
                                            'by': 'x'}).status_code, (404, 405))


if __name__ == '__main__':
    unittest.main()
