"""边缘数据层：工位配置、轮记录与边缘 REST 接口。

这里的判定来自内核对 tests.fixtures 合成事件流的判断，不代表识别精度；
复核与合规统计属于 PC／看板侧，不在本仓库。
依赖 config/pushed/published 下已发布的工艺与绑定，以及仓库里的工位配置（测试里用临时副本）。
边界：只覆盖 Orin 侧读写与接口，不做看板页面与统计。
"""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import edge.tools.config
from edge.records import cycles
from edge.station import stations
from edge.records.cycles import CycleStore
from edge.records.judging import closed_judgment, cycle_view, open_state
from tests.fixtures import fixture

STATION = 'station40'


def published():
    """取参考工位当前上线的工艺、绑定与动作库。"""
    station = stations.load(STATION)
    recipe, binding = stations.published(station)
    return station, recipe, binding, edge.tools.config.load_library()['atoms']


def judged(case='normal'):
    """用合成事件流跑一次闭合判定，返回视图与判定结果。"""
    station, recipe, binding, atoms = published()
    sim = fixture(recipe, binding, case)
    run = sim['run']
    view = cycle_view(recipe, binding, atoms, sim['observations'], run['source'], run['start_s'], run['end_s'])
    return view, closed_judgment(view)


def record(store, judgment, source='replay', started_at='2026-11-19T08:30:00+08:00', **extra):
    """按判定结果拼一条轮记录；来源、开始时间与窗口都是合成值。"""
    station, recipe, binding, _ = published()
    return cycles.build_record(judgment, station=STATION, source=source, recipe=recipe, binding=binding,
                               started_at=started_at, window={'start_s': 0.0, 'end_s': 60.0},
                               end_reason='window_end', cycle_id=store.new_id(STATION, started_at), **extra)


class JudgmentTest(unittest.TestCase):
    """判定结果到轮记录的转换规则（置信度取最低值）。"""

    def test_steps_carry_the_lowest_confidence_of_their_occurrences(self):
        """验证一个工步的记录取它各次出现里最低的置信度，没给置信度的工步保持为空。"""
        station, recipe, binding, atoms = published()
        sim = fixture(recipe, binding, 'normal')
        observations = [dict(o) for o in sim['observations']]
        for o in observations:
            if o.get('fixtureCheckId') == 'install-couplings':
                o['confidence'] = 0.9 if o.get('target') == 'coupling_A' else 0.6
        run = sim['run']
        view = cycle_view(recipe, binding, atoms, observations, run['source'], run['start_s'], run['end_s'])
        steps = {s['check']: s for s in cycles.steps_of(closed_judgment(view))}
        self.assertEqual(steps['install-couplings']['confidence'], 0.6)
        self.assertIsNone(steps['install-nuts']['confidence'])


class StationTest(unittest.TestCase):
    """工位配置校验：参考配置、RTSP 账号写法、凭据来源、运行参数与班次查找。"""

    def test_reference_station_is_valid(self):
        """验证仓库里的参考工位配置本身没有任何校验错误。"""
        self.assertEqual(stations.errors(stations.load(STATION)), [])

    def test_rtsp_rules(self):
        """验证 RTSP 地址里直接写密码会被拒，改用 {user}／{password} 占位并给 credentials 才通过。"""
        station = copy.deepcopy(stations.load(STATION))
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://admin:secret@10.0.0.2:554/Streaming/Channels/101'}
        self.assertTrue(any('不能直接写密码' in e for e in stations.errors(station)))
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101'}
        self.assertTrue(any('credentials' in e for e in stations.errors(station)))
        station['source']['credentials'] = 'HIK_S40'
        self.assertEqual(stations.errors(station), [])

    def test_credentials_from_environment_then_secrets_file(self):
        """验证账号先取环境变量、再退到 secrets.json，并按 URL 编码拼进地址；都没有时抛 ValueError。"""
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
        """验证非法采样间隔、未知设备、未登记的 engine、负的超时与不存在的检查项都会进错误清单。"""
        station = copy.deepcopy(stations.load(STATION))
        station['runtime'] = {'sampleIntervalS': 0, 'device': 'tpu', 'engines': {'nope': 'x.engine'}}
        station['cycle'] = {'mode': 'kernel_complete', 'idleTimeoutS': -1}
        station['developmentTrust'] = ['no-such-check']
        problems = ' '.join(stations.errors(station))
        for text in ('sampleIntervalS', 'device', 'nope', 'idleTimeoutS', 'no-such-check'):
            self.assertIn(text, problems)

    def test_shift_lookup_handles_overnight(self):
        """验证班次查找能处理跨夜班（20:00→08:00），没有班次配置时返回 None。"""
        station = {'shifts': [{'name': '白班', 'start': '08:00', 'end': '20:00'},
                              {'name': '夜班', 'start': '20:00', 'end': '08:00'}]}
        self.assertEqual(stations.shift_of(station, '08:00'), '白班')
        self.assertEqual(stations.shift_of(station, '23:10'), '夜班')
        self.assertEqual(stations.shift_of(station, '03:00'), '夜班')
        self.assertIsNone(stations.shift_of({}, '03:00'))


class CycleRecordTest(unittest.TestCase):
    """轮记录的落盘与读取：结果、耗时、来源筛选、关键帧目录与标准耗时字段。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = CycleStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_normal_cycle_passes_with_step_times(self):
        """验证正常轮记 PASS／ok，各步 outcome 都是 done 且耗时非负，结束时刻按起止与窗口推出。"""
        _, judgment = judged('normal')
        r = record(self.store, judgment)
        self.assertEqual((r['kernelStatus'], r['result']), ('PASS', 'ok'))
        self.assertTrue(all(s['outcome'] == 'done' for s in r['steps']))
        self.assertTrue(all(s['durationS'] is not None and s['durationS'] >= 0 for s in r['steps']))
        self.assertEqual(r['endedAt'], '2026-11-19T08:31:00+08:00')

    def test_missing_step_fails_and_names_the_step(self):
        """验证缺步的轮记 ng 并点名失败工步；missing 的工步没有完成时刻。"""
        _, judgment = judged('missing')
        r = record(self.store, judgment)
        self.assertEqual(r['result'], 'ng')
        failed = [s['check'] for s in r['steps'] if s['outcome'] == 'failed']
        self.assertTrue(failed)
        self.assertTrue(all(s['completedS'] is None for s in r['steps'] if s['status'] == 'missing'))

    def test_standard_durations_are_validated_and_carried(self):
        """验证标准耗时为负时校验报错，改成正数后随轮记录带出。"""
        from edge.judging.kernel import recipe_errors
        station, recipe, binding, atoms = published()
        recipe = copy.deepcopy(recipe)
        check = recipe['cards'][0]['checks'][0]
        check['standardS'] = -3
        self.assertTrue(any('标准耗时' in e for e in recipe_errors(recipe, binding, atoms)))
        check['standardS'] = 12.5
        self.assertFalse(any('标准耗时' in e for e in recipe_errors(recipe, binding, atoms)))
        self.assertEqual(cycles.standard_durations(recipe), {check['id']: 12.5})

    def test_unseen_step_is_uncertain_not_failed(self):
        """验证未观测的工步不会一律算失败：unknown 记 uncertain，带顺序问题的 review 才记 failed。"""
        node = lambda check, status: {'check': check, 'target': None, 'name': check, 'observations': [],
                                      'final': {'state': 'idle', 'kernelStatus': {'status': status}}}
        judgment = {'observations': [], 'timeline': [], 'nodes': [node('a', 'unknown'), node('b', 'review')],
                    'issues': [{'type': 'missing_step', 'label': 'a'}, {'type': 'wrong_order', 'label': 'b'}]}
        self.assertEqual([s['outcome'] for s in cycles.steps_of(judgment)], ['uncertain', 'failed'])

    def test_open_state_reports_running_until_closed(self):
        """验证未闭合的轮始终报 RUNNING：走到窗口末帧才算完成，之前不完整并给出下一步。"""
        view, _ = judged('normal')
        state = open_state(view, view['end_s'])
        self.assertEqual(state['status'], 'RUNNING')
        self.assertTrue(state['complete'])
        early = open_state(view, view['start_s'] + 0.5)
        self.assertFalse(early['complete'])
        self.assertTrue(early['next'])

    def test_records_are_kept_per_source_and_reject_unknown_sources(self):
        """验证轮记录按来源筛选（live／replay 互不串），写入未知来源时抛 ValueError。"""
        _, judgment = judged('normal')
        self.store.append(record(self.store, judgment, 'replay'))
        self.assertEqual(len(self.store.cycles(STATION, ('live',))), 0)
        self.assertEqual(len(self.store.cycles(STATION, ('replay',))), 1)
        self.assertEqual(len(self.store.cycles(STATION)), 1)
        with self.assertRaises(ValueError):
            self.store.append({**record(self.store, judgment), 'source': 'other'})

    def test_keyframe_dir_rejects_other_station_ids(self):
        """验证关键帧目录只接受本工位的轮 id，别的工位或带路径片段的 id 一律拒绝。"""
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, 'station41-20261119-000000-abcd')
        with self.assertRaises(ValueError):
            self.store.keyframe_dir(STATION, f'{STATION}-../x')


class EdgeApiTest(unittest.TestCase):
    """边缘 REST 接口：工位列表、轮记录分页与错误码、下发换型；配置与数据都在临时目录。"""

    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from edge.tools.api import edge_router
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = edge.tools.config.CONFIG_ROOT
        shutil.copytree(root / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(root / 'pushed' / 'published' / 'recipes' / 'oil-tank',
                        self.configs / 'pushed' / 'published' / 'recipes' / 'oil-tank')
        shutil.copytree(root / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference',
                        self.configs / 'pushed' / 'published' / 'bindings' / 'oil-tank-station40-reference')
        # 下发用例要切到“另一个已发布版本”：仓库只保留在用版本，这里在沙箱里复制当前工艺造下一版
        recipe = edge.tools.config.load('recipes', 'oil-tank', None, self.configs)
        self.next_version = recipe['version'] + 1
        (self.configs / 'pushed' / 'published' / 'recipes' / 'oil-tank' / f'v{self.next_version}.json').write_text(
            json.dumps({**copy.deepcopy(recipe), 'version': self.next_version}, ensure_ascii=False), encoding='utf-8')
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

        app.include_router(edge_router(self.store, self.configs))
        self.client = TestClient(app)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_stations_and_local_cycles(self):
        """验证工位列表无错误、轮记录默认只给 live 来源，按 replay 分页倒序返回，未知来源给 400。"""
        listed = self.client.get('/api/edge/stations').json()['stations']
        self.assertEqual([s['id'] for s in listed], [STATION])
        self.assertEqual(listed[0]['errors'], [])
        _, normal = judged('normal')
        _, missing = judged('missing')
        ok = self.store.append(record(self.store, normal))
        ng = self.store.append(record(self.store, missing, started_at='2026-11-19T09:30:00+08:00'))
        live = self.client.get(f'/api/edge/stations/{STATION}/cycles').json()
        self.assertEqual(live['total'], 0)
        page = self.client.get(f'/api/edge/stations/{STATION}/cycles?sources=replay&limit=5').json()
        self.assertEqual([c['id'] for c in page['cycles']], [ng['id'], ok['id']])
        one = self.client.get(f'/api/edge/stations/{STATION}/cycles/{ng["id"]}').json()
        self.assertEqual((one['id'], one['result']), (ng['id'], 'ng'))
        self.assertEqual(self.client.get(f'/api/edge/stations/{STATION}/cycles?sources=bogus').status_code, 400)
        self.assertEqual(self.client.post(f'/api/edge/overview').status_code, 404)

    def test_deploy_validates_and_records(self):
        """验证下发未发布版本被拒，下发已发布版本后上线指针与记录都更新，未知工位返回 404。"""
        bad = self.client.put(f'/api/edge/stations/{STATION}/deploy',
                              json={'recipe': {'id': 'oil-tank', 'version': 99},
                                    'binding': {'id': 'oil-tank-station40-reference', 'version': 4}, 'by': 'x'})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.put(f'/api/edge/stations/{STATION}/deploy',
                             json={'recipe': {'id': 'oil-tank', 'version': self.next_version},
                                   'binding': {'id': 'oil-tank-station40-reference', 'version': 4}, 'by': '工艺B'})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['deploy']['recipe']['version'], self.next_version)
        self.assertEqual(ok.json()['lastDeployment']['by'], '工艺B')
        self.assertEqual(stations.load(STATION, self.configs)['deploy']['recipe']['version'], self.next_version)
        self.assertEqual(self.client.get('/api/edge/stations/nope').status_code, 404)


class ReceiveConfigTest(unittest.TestCase):
    """PC 下发换型结果：版本只增不改，非法内容拒绝，已有版本照旧能跑。"""

    def setUp(self):
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from edge.tools.api import edge_router
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        shutil.copytree(edge.tools.config.CONFIG_ROOT / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(edge.tools.config.CONFIG_ROOT / 'pushed' / 'published',
                        self.configs / 'pushed' / 'published')
        self.store = CycleStore(self.tmp / 'stations')
        app = FastAPI()

        @app.exception_handler(ValueError)
        async def bad(request, error):
            return JSONResponse({'error': str(error)}, status_code=400)

        @app.exception_handler(KeyError)
        async def missing(request, error):
            return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

        app.include_router(edge_router(self.store, self.configs))
        self.client = TestClient(app)
        self.url = f'/api/edge/stations/{STATION}/config'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def next_pair(self):
        """一个合法的换型：下一版工艺配当前绑定。"""
        recipe = edge.tools.config.load('recipes', 'oil-tank', None, self.configs)
        binding = edge.tools.config.load('bindings', 'oil-tank-station40-reference', None, self.configs)
        changed = copy.deepcopy(recipe)
        changed['version'] = recipe['version'] + 1
        changed['title'] = recipe['title'] + '（换型）'
        return changed, binding

    def test_receive_writes_versions_and_deploys(self):
        """验证缺 by 的下发被拒；正常下发写出新版本且只写一次，同内容再下发不重写但记一条 receive。"""
        recipe, binding = self.next_pair()
        refused = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': ''})
        self.assertEqual(refused.status_code, 400)
        done = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(done.status_code, 200, done.text)
        view = done.json()
        self.assertEqual(view['deploy']['recipe']['version'], recipe['version'])
        self.assertEqual(view['lastDeployment']['kind'], 'receive')
        self.assertEqual([w['written'] for w in view['written']], [True, False])
        self.assertTrue(edge.tools.config.path_of('recipes', 'oil-tank', recipe['version'], self.configs).exists())
        again = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': '工艺C'}).json()
        self.assertEqual([w['written'] for w in again['written']], [False, False])
        self.assertEqual(again['lastDeployment']['by'], '工艺C')
        self.assertEqual(stations.load(STATION, self.configs)['deploy']['recipe']['version'], recipe['version'])

    def test_receive_creates_missing_station(self):
        """验证工位配置文件缺失时会按收到的工艺／绑定新建工位，再次下发不再标记 created。"""
        path = stations.path_of(STATION, self.configs)
        path.unlink(missing_ok=True)
        recipe, binding = self.next_pair()
        done = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(done.json()['created'])
        created = stations.load(STATION, self.configs)
        self.assertEqual(created['id'], STATION)
        self.assertEqual(created['deploy']['recipe']['version'], recipe['version'])
        self.assertEqual(created['source']['kind'], 'file')
        self.assertEqual(stations.errors(created, self.configs), [])
        again = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': '工艺C'})
        self.assertFalse(again.json()['created'])

    def test_receive_updates_existing_station_fields(self):
        """已存在的工位再次下发时，station 段给出的相机源／轮切分要写进本地配置，id 不被改。"""
        recipe, binding = self.next_pair()
        source = {'kind': 'usb', 'device': 0, 'width': 1280, 'height': 720, 'fps': 30, 'fourcc': 'MJPG'}
        done = self.client.post(self.url, json={
            'recipe': recipe, 'binding': binding, 'by': '工艺B',
            'station': {'id': 'other', 'source': source,
                        'cycle': {'mode': 'kernel_complete', 'idleTimeoutS': 60}}})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertFalse(done.json()['created'])
        self.assertEqual(done.json()['updated'], ['source', 'cycle'])
        saved = stations.load(STATION, self.configs)
        self.assertEqual(saved['id'], STATION)
        self.assertEqual(saved['source'], source)
        self.assertEqual(saved['cycle']['idleTimeoutS'], 60)
        self.assertEqual(saved['name'], '40工位 · 油箱组件')
        self.assertEqual(saved['deploy']['recipe']['version'], recipe['version'])
        self.assertEqual(stations.errors(saved, self.configs), [])

    def test_receive_keeps_local_engines_when_runtime_partial(self):
        """PC 只调采样节奏时，本机 engines 路径不能被整段替换清空。"""
        from unittest.mock import patch
        recipe, binding = self.next_pair()
        before = stations.load(STATION, self.configs)['runtime']['engines']
        with patch('edge.station.deploy.tensorrt_runtime', return_value=None):
            done = self.client.post(self.url, json={
                'recipe': recipe, 'binding': binding, 'by': '工艺B',
                'station': {'runtime': {'sampleIntervalS': 0.5}}})
        self.assertEqual(done.status_code, 200, done.text)
        saved = stations.load(STATION, self.configs)
        self.assertEqual(saved['runtime']['engines'], before)
        self.assertEqual(saved['runtime']['sampleIntervalS'], 0.5)

    def test_receive_rejects_bad_station_segment(self):
        """station 段不合法（这里缺 device）时整条拒绝，本地工位文件保持原样。"""
        recipe, binding = self.next_pair()
        path = stations.path_of(STATION, self.configs)
        before = path.read_text(encoding='utf-8')
        refused = self.client.post(self.url, json={
            'recipe': recipe, 'binding': binding, 'by': '工艺B',
            'station': {'source': {'kind': 'usb'}}})
        self.assertEqual(refused.status_code, 400)
        self.assertIn('device', refused.json()['error'])
        self.assertEqual(path.read_text(encoding='utf-8'), before)

    def test_missing_station_does_not_invent_a_source(self):
        """验证没有可用录像时不会凭空造视频源：下发被拒（提到 station.source）且不留下工位文件。"""
        from unittest.mock import patch
        path = stations.path_of(STATION, self.configs)
        path.unlink(missing_ok=True)
        recipe, binding = self.next_pair()
        with patch('edge.records.videos.load_registry', return_value={'videos': []}):
            refused = self.client.post(self.url, json={'recipe': recipe, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(refused.status_code, 400)
        self.assertIn('station.source', refused.json()['error'])
        self.assertFalse(path.exists())

    def test_tensorrt_runtime_uses_fingerprinted_engines(self):
        """验证只有 manifest 里指纹一致的 engine 才会写进 runtime，指纹变了就返回 None。"""
        from edge.station.deploy import tensorrt_runtime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'models' / 'engines' / 'demo-v4'
            folder.mkdir(parents=True)
            (folder / 'parts.engine').write_bytes(b'engine')
            binding = {'id': 'demo', 'models': {'parts': {'kind': 'detector', 'sha256': 'same'},
                                                'hands': {'kind': 'hands'}}}
            (folder / 'manifest.json').write_text(json.dumps({'models': [
                {'model': 'parts', 'sha256': 'same'}]}), encoding='utf-8')
            self.assertEqual(tensorrt_runtime(binding, root),
                             {'device': 'cuda:0', 'engines': {'parts': 'models/engines/demo-v4/parts.engine'}})
            binding['models']['parts']['sha256'] = 'changed'
            self.assertIsNone(tensorrt_runtime(binding, root))

    def test_conflicting_or_invalid_bundle_is_refused(self):
        """验证同版本改内容和内容不合法的下发都被拒，工位仍停在原来的上线版本。"""
        recipe, binding = self.next_pair()
        self.assertEqual(self.client.post(self.url, json={'recipe': recipe, 'binding': binding,
                                                          'by': '工艺B'}).status_code, 200)
        changed = copy.deepcopy(recipe)
        changed['title'] = '同版本改内容'
        conflict = self.client.post(self.url, json={'recipe': changed, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(conflict.status_code, 400)
        self.assertIn('已存在且内容不同', conflict.json()['error'])
        broken = copy.deepcopy(recipe)
        broken['version'] = recipe['version'] + 1
        broken['cards'] = []
        invalid = self.client.post(self.url, json={'recipe': broken, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(stations.load(STATION, self.configs)['deploy']['recipe']['version'], recipe['version'])


if __name__ == '__main__':
    unittest.main()
