"""Board data layer: station configs, cycle records, reviews, statistics, synthetic demo cycles and routes.

Judgments here come from the kernel on synthetic event streams; nothing is
recognition accuracy.
"""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import sop_configs
from prototype_sop import platform_api
from prototype_sop.board import cycles, stations, stats, synthetic
from prototype_sop.board.cycles import CycleStore
from prototype_sop.board.judging import closed_judgment, cycle_view, open_state

STATION = 'station40'


def published():
    station = stations.load(STATION)
    recipe, binding = stations.published(station)
    return station, recipe, binding, sop_configs.load_library()['atoms']


def judged(case='normal'):
    station, recipe, binding, atoms = published()
    sim = platform_api.simulate(recipe, binding, case)
    run = sim['run']
    view = cycle_view(recipe, binding, atoms, sim['observations'], run['source'], run['start_s'], run['end_s'])
    return view, closed_judgment(view)


def record(store, judgment, source='replay', started_at='2026-11-19T08:30:00+08:00', **extra):
    station, recipe, binding, _ = published()
    return cycles.build_record(judgment, station=STATION, source=source, recipe=recipe, binding=binding,
                               started_at=started_at, window={'start_s': 0.0, 'end_s': 60.0},
                               end_reason='window_end', cycle_id=store.new_id(STATION, started_at), **extra)


class StationTest(unittest.TestCase):
    def test_reference_station_is_valid(self):
        self.assertEqual(stations.errors(stations.load(STATION)), [])

    def test_rtsp_rules(self):
        station = copy.deepcopy(stations.load(STATION))
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://admin:secret@10.0.0.2:554/Streaming/Channels/101'}
        self.assertTrue(any('不能直接写密码' in e for e in stations.errors(station)))
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101'}
        self.assertTrue(any('credentials' in e for e in stations.errors(station)))
        station['source']['credentials'] = 'HIK_S40'
        self.assertEqual(stations.errors(station), [])

    def test_credentials_from_environment_then_secrets_file(self):
        station = copy.deepcopy(stations.load(STATION))
        station['source'] = {'kind': 'rtsp', 'credentials': 'HIK_S40',
                             'url': 'rtsp://{user}:{password}@10.0.0.2:554/Streaming/Channels/101'}
        with tempfile.TemporaryDirectory() as tmp:
            env = {'HIK_S40_USER': 'op', 'HIK_S40_PASSWORD': 'p@ss/word'}
            self.assertEqual(stations.stream_url(station, tmp, env),
                             'rtsp://op:p%40ss%2Fword@10.0.0.2:554/Streaming/Channels/101')
            with self.assertRaises(ValueError):
                stations.stream_url(station, tmp, {})
            secrets = stations.secrets_path(STATION, tmp)
            secrets.parent.mkdir(parents=True)
            secrets.write_text(json.dumps({'password': 'x'}), encoding='utf-8')
            self.assertEqual(stations.stream_url(station, tmp, {}), 'rtsp://admin:x@10.0.0.2:554/Streaming/Channels/101')

    def test_bad_runtime_cycle_and_trust(self):
        station = copy.deepcopy(stations.load(STATION))
        station['runtime'] = {'sampleIntervalS': 0, 'device': 'tpu', 'engines': {'nope': 'x.engine'}}
        station['cycle'] = {'mode': 'kernel_complete', 'idleTimeoutS': -1}
        station['developmentTrust'] = ['no-such-check']
        problems = ' '.join(stations.errors(station))
        for text in ('sampleIntervalS', 'device', 'nope', 'idleTimeoutS', 'no-such-check'):
            self.assertIn(text, problems)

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

    def test_normal_cycle_passes_with_step_times(self):
        _, judgment = judged('normal')
        r = record(self.store, judgment)
        self.assertEqual((r['kernelStatus'], r['result']), ('PASS', 'ok'))
        self.assertTrue(all(s['outcome'] == 'done' for s in r['steps']))
        self.assertTrue(all(s['durationS'] is not None and s['durationS'] >= 0 for s in r['steps']))
        self.assertEqual(r['endedAt'], '2026-11-19T08:31:00+08:00')

    def test_missing_step_fails_and_names_the_step(self):
        _, judgment = judged('missing')
        r = record(self.store, judgment)
        self.assertEqual(r['result'], 'ng')
        failed = [s['check'] for s in r['steps'] if s['outcome'] == 'failed']
        self.assertTrue(failed)
        self.assertTrue(all(s['completedS'] is None for s in r['steps'] if s['status'] == 'missing'))

    def test_standard_durations_are_validated_and_carried(self):
        from sop_kernel import recipe_errors
        station, recipe, binding, atoms = published()
        recipe = copy.deepcopy(recipe)
        check = recipe['cards'][0]['checks'][0]
        check['standardS'] = -3
        self.assertTrue(any('标准耗时' in e for e in recipe_errors(recipe, binding, atoms)))
        check['standardS'] = 12.5
        self.assertFalse(any('标准耗时' in e for e in recipe_errors(recipe, binding, atoms)))
        self.assertEqual(cycles.standard_durations(recipe), {check['id']: 12.5})

    def test_unseen_step_is_uncertain_not_failed(self):
        node = lambda check, status: {'check': check, 'target': None, 'name': check, 'observations': [],
                                      'final': {'state': 'idle', 'kernelStatus': {'status': status}}}
        judgment = {'observations': [], 'timeline': [], 'nodes': [node('a', 'unknown'), node('b', 'review')],
                    'issues': [{'type': 'missing_step', 'label': 'a'}, {'type': 'wrong_order', 'label': 'b'}]}
        self.assertEqual([s['outcome'] for s in cycles.steps_of(judgment)], ['uncertain', 'failed'])

    def test_open_state_reports_running_until_closed(self):
        view, _ = judged('normal')
        state = open_state(view, view['end_s'])
        self.assertEqual(state['status'], 'RUNNING')
        self.assertTrue(state['complete'])
        early = open_state(view, view['start_s'] + 0.5)
        self.assertFalse(early['complete'])
        self.assertTrue(early['next'])

    def test_synthetic_kept_apart_and_clearable(self):
        _, judgment = judged('normal')
        self.store.append(record(self.store, judgment, 'replay'))
        self.store.append(record(self.store, judgment, 'synthetic', '2026-11-19T09:00:00+08:00'))
        self.assertEqual(len(self.store.cycles(STATION, ('live',))), 0)
        self.assertEqual(len(self.store.cycles(STATION, ('replay',))), 1)
        self.assertEqual(len(self.store.cycles(STATION)), 2)
        self.assertEqual(self.store.clear_synthetic(STATION), 1)
        self.assertEqual(len(self.store.cycles(STATION)), 1)
        with self.assertRaises(ValueError):
            self.store.append({**record(self.store, judgment), 'source': 'other'})

    def test_review_overrides_and_revocation_restores(self):
        _, judgment = judged('missing')
        r = self.store.append(record(self.store, judgment))
        with self.assertRaises(ValueError):
            self.store.add_review(STATION, r['id'], 'ok', '')
        review = self.store.add_review(STATION, r['id'], 'ok', '质检A', '误报：遮挡')
        merged = cycles.with_reviews(self.store.cycles(STATION), self.store.reviews(STATION))[0]
        self.assertEqual((merged['result'], merged['effective']), ('ng', 'ok'))
        self.store.revoke_review(STATION, review['n'], '质检A')
        with self.assertRaises(ValueError):
            self.store.revoke_review(STATION, review['n'], '质检A')
        merged = cycles.with_reviews(self.store.cycles(STATION), self.store.reviews(STATION))[0]
        self.assertEqual(merged['effective'], 'ng')

    def test_keyframe_dir_rejects_other_station_ids(self):
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, 'station41-20261119-000000-abcd')
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, f'{STATION}-../x')


def fake(effective, steps=(), started='2026-11-19T08:00:00+08:00', duration=60.0, review=None, shift=None, issues=()):
    return {'id': f'c-{started}', 'startedAt': started, 'durationS': duration, 'effective': effective,
            'review': review, 'shift': shift, 'endReason': 'complete', 'source': 'live', 'issues': list(issues),
            'steps': [{'check': c, 'target': None, 'name': c, 'outcome': o, 'durationS': d, 'standardS': std}
                      for c, o, d, std in steps]}


class StatsTest(unittest.TestCase):
    def test_compliance_is_per_cycle_and_skips_pending(self):
        records = [fake('ok'), fake('ok'), fake('ng'), fake('review'), fake('ok', review={'verdict': 'ok'})]
        totals = stats.counts(records)
        self.assertEqual((totals['ok'], totals['ng'], totals['pending'], totals['reviewed']), (3, 1, 1, 1))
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


class SyntheticTest(unittest.TestCase):
    def test_generated_cycles_are_marked_judged_and_reproducible(self):
        station, recipe, binding, atoms = published()
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            first = synthetic.generate(CycleStore(a), station, recipe, binding, atoms, 12, seed=3)
            second = synthetic.generate(CycleStore(b), station, recipe, binding, atoms, 12, seed=3)
            self.assertEqual(len(CycleStore(a).cycles(STATION, ('synthetic',))), 12)
            self.assertEqual(len(CycleStore(a).cycles(STATION, ('live', 'replay'))), 0)
        self.assertTrue(all(r['source'] == 'synthetic' and r['synthetic']['case'] in synthetic.CASES for r in first))
        self.assertEqual([(r['synthetic']['case'], r['result'], r['durationS']) for r in first],
                         [(r['synthetic']['case'], r['result'], r['durationS']) for r in second])
        for r in first:
            if r['synthetic']['case'] == 'normal':
                self.assertEqual(r['result'], 'ok')
            if r['synthetic']['case'] == 'missing':
                self.assertEqual(r['result'], 'ng')
        starts = [r['startedAt'] for r in first]
        self.assertEqual(starts, sorted(starts))
        with tempfile.TemporaryDirectory() as c:
            with self.assertRaises(ValueError):
                synthetic.generate(CycleStore(c), station, recipe, binding, atoms, 0)


class BoardApiTest(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from prototype_sop.board.api import board_router
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = sop_configs.CONFIG_ROOT
        shutil.copytree(root / 'stations', self.configs / 'stations')
        shutil.copytree(root / 'recipes' / 'oil-tank', self.configs / 'recipes' / 'oil-tank')
        shutil.copytree(root / 'bindings' / 'oil-tank-station40-reference',
                        self.configs / 'bindings' / 'oil-tank-station40-reference')
        self.store = CycleStore(self.tmp / 'stations')
        app = FastAPI()

        @app.exception_handler(ValueError)
        async def bad(request, error):
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': str(error)}, status_code=400)

        @app.exception_handler(KeyError)
        async def missing(request, error):
            from fastapi.responses import JSONResponse
            return JSONResponse({'error': str(error)}, status_code=404)

        app.include_router(board_router(self.store, self.configs))
        self.client = TestClient(app)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_stations_synthetic_summary_and_review(self):
        listed = self.client.get('/api/board/stations').json()['stations']
        self.assertEqual([s['id'] for s in listed], [STATION])
        self.assertEqual(listed[0]['errors'], [])
        self.assertEqual(self.client.post(f'/api/board/stations/{STATION}/synthetic',
                                          json={'count': 20, 'seed': 1}).json(), {'written': 20})
        live = self.client.get(f'/api/board/stations/{STATION}/summary').json()
        self.assertEqual(live['totals']['cycles'], 0)
        demo = self.client.get(f'/api/board/stations/{STATION}/summary?sources=synthetic&bucket=hour').json()
        self.assertEqual(demo['totals']['cycles'], 20)
        page = self.client.get(f'/api/board/stations/{STATION}/cycles?sources=synthetic&results=ng&limit=5').json()
        self.assertTrue(all(c['effective'] == 'ng' for c in page['cycles']))
        if page['cycles']:
            cid = page['cycles'][0]['id']
            reviewed = self.client.post(f'/api/board/stations/{STATION}/cycles/{cid}/reviews',
                                        json={'verdict': 'ok', 'by': '质检A'}).json()
            self.assertEqual(reviewed['effective'], 'ok')
            n = reviewed['reviewHistory'][-1]['n']
            back = self.client.post(f'/api/board/stations/{STATION}/reviews/{n}/revoke', json={'by': '质检A'}).json()
            self.assertEqual(back['effective'], 'ng')
        self.assertEqual(self.client.get('/api/board/stations/station40/summary?sources=bogus').status_code, 400)
        overview = self.client.get('/api/board/overview?sources=synthetic').json()['stations']
        self.assertEqual(overview[0]['totals']['cycles'], 20)
        self.assertEqual(self.client.delete(f'/api/board/stations/{STATION}/synthetic').json(), {'removed': 20})

    def test_deploy_validates_and_records(self):
        bad = self.client.put(f'/api/board/stations/{STATION}/deploy',
                              json={'recipe': {'id': 'oil-tank', 'version': 99},
                                    'binding': {'id': 'oil-tank-station40-reference', 'version': 3}, 'by': 'x'})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.put(f'/api/board/stations/{STATION}/deploy',
                             json={'recipe': {'id': 'oil-tank', 'version': 5},
                                   'binding': {'id': 'oil-tank-station40-reference', 'version': 3}, 'by': '工艺B'})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['deploy']['recipe']['version'], 5)
        self.assertEqual(ok.json()['lastDeployment']['by'], '工艺B')
        self.assertEqual(stations.load(STATION, self.configs)['deploy']['recipe']['version'], 5)
        self.assertEqual(self.client.get('/api/board/stations/nope').status_code, 404)


if __name__ == '__main__':
    unittest.main()
