"""工单与模型下发：请求内容、Orin 地址、指纹与下发留痕。

下发对象用假的 poster 记录 URL 与内容，不真的连 Orin。
"""
import base64
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app.configs
from app.models import dispatch as model_dispatch
from app.reporting import records
from app.station import connections, control, deploy, stations as station_files, workorders
from app.video import video_registry


class FakeEdge:
    def __init__(self, reply=None):
        self.calls, self.reply = [], reply or {'workorder': {'number': 'WO-1'}, 'station': {'id': 'station40'}}

    def __call__(self, url, *, token=None, payload=None, body=None, content_type=None, timeout=10):
        self.calls.append({'url': url, 'token': token, 'payload': payload, 'timeout': timeout})
        return self.reply


class SourceTest(unittest.TestCase):
    """页面上的相机源：只改 source，其余配置不动；来源校验不过不落盘。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'app'
        (self.configs / 'stations').mkdir(parents=True)
        original = json.loads((Path(app.configs.CONFIG_ROOT) / 'stations' / 'station40.json').read_text(encoding='utf-8'))
        station_files.save({**original, 'shifts': [{'name': '早班', 'start': '08:00', 'end': '20:00'}]}, self.configs)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pending_versions_when_newer_ones_are_published(self):
        """对象与工位发布新版本后，工位页要知道还有没下发的新版本。"""
        station = station_files.load('station40', self.configs)
        self.assertEqual(station_files.pending(station, self.configs), {})
        for kind, config_id, version in (('recipes', 'oil-tank', 7),
                                         ('bindings', 'oil-tank-station40-reference', 4)):
            folder = self.configs / kind / config_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'v{version}.json').write_text('{}', encoding='utf-8')
        self.assertEqual(station_files.latest(station, self.configs)['binding'],
                         {'id': 'oil-tank-station40-reference', 'version': 4})
        self.assertEqual(station_files.pending(station, self.configs),
                         {'recipe': {'deployed': 6, 'latest': 7},
                          'binding': {'deployed': 3, 'latest': 4}})

    def test_switches_to_a_camera_and_keeps_the_rest(self):
        before = station_files.load('station40', self.configs)
        source = station_files.save_source('station40', {
            'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101',
            'credentials': 'HIK_STATION40', 'transport': 'tcp', 'decoder': 'auto', 'codec': 'h264'}, self.configs)
        after = station_files.load('station40', self.configs)
        self.assertEqual(source['kind'], 'rtsp')
        self.assertEqual(after['source'], source)
        self.assertEqual(after['deploy'], before['deploy'])
        self.assertEqual(after['shifts'], before['shifts'])
        self.assertEqual(station_files.source_errors(after['source']), [])

    def test_rejects_sources_that_cannot_run(self):
        before = station_files.load('station40', self.configs)['source']
        bad = [{'kind': 'rtsp', 'url': 'rtsp://admin:secret@192.168.1.64:554/x', 'credentials': 'HIK'},
               {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@192.168.1.64:554/x'},
               {'kind': 'rtsp', 'url': 'http://192.168.1.64/x'},
               {'kind': 'rtsp', 'url': 'rtsp://192.168.1.64/x', 'codec': 'mjpeg'},
               {'kind': 'file'},
               {'kind': 'usb'},
               {'kind': 'camera'}]
        for source in bad:
            with self.assertRaises(ValueError):
                station_files.save_source('station40', source, self.configs)
        self.assertEqual(station_files.load('station40', self.configs)['source'], before)

    def test_video_source_keeps_the_registered_fingerprint(self):
        source = station_files.save_source('station40', {'kind': 'file', 'video': 'a' * 64, 'loop': False},
                                           self.configs)
        self.assertEqual(source['video'], 'a' * 64)
        self.assertFalse(source['loop'])

    def test_usb_camera_source(self):
        source = station_files.save_source('station40', {
            'kind': 'usb', 'device': '/dev/video0', 'width': 1280, 'height': 720, 'fps': 30, 'fourcc': 'MJPG',
        }, self.configs)
        self.assertEqual((source['kind'], source['device'], source['width'], source['fps']), ('usb', '/dev/video0', 1280, 30))
        self.assertEqual(station_files.load('station40', self.configs)['source'], source)
        # Orin 两种 device 写法都收：摄像头序号或 /dev/videoN 路径。
        by_index = station_files.save_source('station40', {'kind': 'usb', 'device': 0}, self.configs)
        self.assertEqual(by_index, {'kind': 'usb', 'device': 0})
        for bad in ({'kind': 'usb'},
                    {'kind': 'usb', 'device': 'video0'},
                    {'kind': 'usb', 'device': -1},
                    {'kind': 'usb', 'device': '/dev/video0', 'width': 0},
                    {'kind': 'usb', 'device': '/dev/video0', 'fps': -1},
                    {'kind': 'usb', 'device': '/dev/video0', 'fourcc': 'RGB'}):
            with self.assertRaises(ValueError):
                station_files.save_source('station40', bad, self.configs)
        self.assertEqual(station_files.load('station40', self.configs)['source'], by_index)

    def test_mvs_camera_source(self):
        """mvs 是海康 USB3 Vision 工业相机（MV-CS050-10UC），字段口径必须与 Orin 一致。"""
        source = station_files.save_source('station40', {
            'kind': 'mvs', 'serial': 'DA9810489', 'exposureAuto': 'continuous', 'gainAuto': 'continuous',
        }, self.configs)
        self.assertEqual((source['kind'], source['serial'], source['exposureAuto']),
                         ('mvs', 'DA9810489', 'continuous'))
        self.assertEqual(station_files.source_errors(source), [])
        self.assertEqual(station_files.load('station40', self.configs)['source'], source)
        # 序列号留空等于“单机自动选择”：空字段不落盘，与 Orin 的口径一致。
        self.assertEqual(station_files.save_source('station40', {'kind': 'mvs', 'serial': ''}, self.configs),
                         {'kind': 'mvs'})
        tuned = station_files.save_source('station40', {
            'kind': 'mvs', 'serial': 'DA9810489', 'width': 2448, 'height': 2048, 'fps': 23,
            'exposureAuto': 'off', 'exposureUs': 8000, 'gainAuto': 'off', 'gain': 0,
        }, self.configs)
        self.assertEqual((tuned['width'], tuned['exposureUs'], tuned['gain']), (2448, 8000, 0))
        for bad in ({'kind': 'mvs', 'serial': 123},
                    {'kind': 'mvs', 'width': 0},
                    {'kind': 'mvs', 'fps': -1},
                    {'kind': 'mvs', 'gain': -1},
                    {'kind': 'mvs', 'exposureAuto': 'always'}):
            with self.assertRaises(ValueError):
                station_files.save_source('station40', bad, self.configs)
        self.assertEqual(station_files.load('station40', self.configs)['source'], tuned)


class LocalVideoRegistryTest(unittest.TestCase):
    """相机源选择本地任意位置录像：支持 mkv 等格式，不强制训练/调参/测试用途，重复登记复用同一条。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.registry = self.tmp / 'registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_registers_mkv_outside_project_and_reuses_same_fingerprint(self):
        video = self.tmp / '现场录像.MKV'
        video.write_bytes(b'fake-mkv-content')
        entry = video_registry.ensure(video, 'station40-camera', '张三', '本机录像', path=self.registry)
        self.assertEqual(entry['sha256'], video_registry.file_sha256(video))
        self.assertEqual(entry['source'], 'station40-camera')
        self.assertIsNone(entry.get('purpose'))
        self.assertEqual(Path(entry['path']), video.resolve())
        again = video_registry.ensure(video, 'station40-camera', '李四', path=self.registry)
        self.assertEqual(again, entry)
        self.assertEqual(len(video_registry.load_registry(self.registry)['videos']), 1)

    def test_rejects_missing_or_unsupported_files(self):
        with self.assertRaisesRegex(ValueError, '找不到'):
            video_registry.ensure(self.tmp / 'missing.mkv', 'station40-camera', path=self.registry)
        bad = self.tmp / 'notes.txt'
        bad.write_text('x', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '不支持'):
            video_registry.ensure(bad, 'station40-camera', path=self.registry)
        empty = self.tmp / 'empty.mkv'
        empty.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, '为空'):
            video_registry.ensure(empty, 'station40-camera', path=self.registry)


class ControlTest(unittest.TestCase):
    """控制指令：启动/停止走 live 接口，其余走 control；地址缺失或动作不认识就拒发。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.patch = mock.patch.object(control, 'DATA', self.tmp)
        self.patch.start()
        self.edges = {'station40': 'http://10.0.0.20:8780'}
        self.calls = FakeEdge(reply={'state': 'running'})

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_start_and_stop_use_the_live_routes(self):
        result = control.send(self.edges, 'station40', {'action': 'start', 'by': '张三'}, poster=self.calls)
        self.assertEqual(self.calls.calls[0]['url'],
                         'http://10.0.0.20:8780/api/edge/stations/station40/live/start')
        self.assertEqual(self.calls.calls[0]['payload'], {'by': '张三'})
        self.assertEqual(result['live'], {'state': 'running'})
        control.send(self.edges, 'station40', {'action': 'stop'}, poster=self.calls)
        self.assertTrue(self.calls.calls[1]['url'].endswith('/live/stop'))

    def test_other_actions_go_to_the_control_route(self):
        control.send(self.edges, 'station40', {'action': 'skip', 'by': '张三'}, poster=self.calls)
        call = self.calls.calls[0]
        self.assertTrue(call['url'].endswith('/api/edge/stations/station40/control'))
        self.assertEqual(call['payload'], {'action': 'skip', 'by': '张三'})

    def test_rejects_unknown_actions_and_missing_address(self):
        with self.assertRaises(ValueError):
            control.send(self.edges, 'station40', {'action': 'reboot'}, poster=self.calls)
        with self.assertRaises(ValueError):
            control.send({}, 'station40', {'action': 'start'}, poster=self.calls)

    def test_status_reads_the_live_endpoint(self):
        seen = {}

        def fetch(url, token=None, timeout=15):
            seen['url'] = url
            return {'state': 'stopped'}
        self.assertEqual(control.status(self.edges, 'station40', fetch=fetch), {'state': 'stopped'})
        self.assertEqual(seen['url'], 'http://10.0.0.20:8780/api/edge/stations/station40/live')

    def test_start_is_remembered_even_when_the_edge_is_down(self):
        def poster(url, **kwargs):
            raise ValueError('连不上 Orin')
        result = control.send(self.edges, 'station40', {'action': 'start', 'by': '张三'}, poster=poster)
        self.assertTrue(result['pending'])
        self.assertIn('连不上 Orin', result['error'])
        self.assertEqual(control.intent('station40'), 'running')

    def test_status_resends_the_remembered_start(self):
        control.remember('station40', 'running', '张三')
        sent = []

        def poster(url, *, token=None, payload=None, timeout=30):
            sent.append(url)
            return {'state': 'running'}
        live = control.status(self.edges, 'station40', fetch=lambda url, token=None, timeout=15: {'state': 'stopped'},
                              poster=poster)
        self.assertEqual(live, {'state': 'running'})
        self.assertTrue(sent[0].endswith('/live/start'))

    def test_stop_is_remembered_and_not_started_again(self):
        control.send(self.edges, 'station40', {'action': 'stop'}, poster=self.calls)
        self.assertEqual(control.intent('station40'), 'stopped')
        called = []

        def poster(url, **kwargs):
            called.append(url)
            return {'state': 'stopped'}
        control.status(self.edges, 'station40', fetch=lambda url, token=None, timeout=15: {'state': 'stopped'},
                       poster=poster)
        self.assertEqual(called, [])


class BoardSettingsTest(unittest.TestCase):
    """看板地址：页面保存的覆盖启动参数，只存地址。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.settings = connections.BoardSettings(self.tmp / 'board.json', 'http://10.0.0.9:8766')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_page_value_wins_over_the_startup_default(self):
        self.assertEqual(self.settings.view(), {'url': 'http://10.0.0.9:8766', 'source': '启动参数'})
        self.settings.set('http://10.0.0.10:8766/')
        self.assertEqual(self.settings.view(), {'url': 'http://10.0.0.10:8766', 'source': '页面配置'})
        self.settings.clear()
        self.assertEqual(self.settings.view(), {'url': 'http://10.0.0.9:8766', 'source': '启动参数'})

    def test_rejects_bad_addresses(self):
        for bad in ('', '192.168.1.10:8766', 'http://10.0.0.9:8766/api'):
            with self.assertRaises(ValueError):
                self.settings.set(bad)
        self.assertEqual(self.settings.view()['source'], '启动参数')


class DeployPushTest(unittest.TestCase):
    """下发工位：同一份内容发给 Orin 与看板；看板失败只报错，不影响 Orin 的结果。"""

    def setUp(self):
        self.calls = []

    def poster(self, url, **kwargs):
        self.calls.append(url)
        return {'ok': True}

    def test_sends_the_same_bundle_to_orin_and_the_board(self):
        uploads = []
        def upload(base, sha, path, **kwargs):
            uploads.append((base, sha, str(path)))
            return {'sha': sha, 'bytes': path.stat().st_size}
        with mock.patch.object(connections, 'upload_video', side_effect=upload), \
                mock.patch.object(connections, 'upload_edge_video', return_value={'exists': True}):
            result = deploy.push(app.configs.CONFIG_ROOT, {'station40': 'http://10.0.0.20:8780'}, 'station40', '张三',
                                 poster=self.poster, board='http://10.0.0.9:8766')
        self.assertTrue(self.calls[0].endswith('/api/edge/stations/station40/config'))
        self.assertTrue(self.calls[1].endswith('/api/board/stations/station40/config'))
        self.assertEqual([url.split('/api/')[0] for url in self.calls],
                         ['http://10.0.0.20:8780', 'http://10.0.0.9:8766'])
        self.assertEqual(result['pushed']['recipe']['version'], 6)
        self.assertIsNone(result['boardError'])
        source = station_files.load('station40', app.configs.CONFIG_ROOT)['source']
        if source.get('kind') == 'file':        # 现场选的可能是相机源，录像同步只在录像源下断言
            self.assertEqual(result['board'], {'ok': True, 'video': {'sha': source['video'],
                                                                      'bytes': Path(uploads[0][2]).stat().st_size}})
            self.assertEqual(uploads[0][0], 'http://10.0.0.9:8766')
        else:
            self.assertEqual(result['board'], {'ok': True})
            self.assertEqual(uploads, [])

    def test_board_failure_is_reported_without_failing_the_edge_push(self):
        def poster(url, **kwargs):
            self.calls.append(url)
            if ':8766' in url:
                raise ValueError('连不上看板')
            return {'ok': True}
        with mock.patch.object(connections, 'upload_edge_video', return_value={'exists': True}):
            result = deploy.push(app.configs.CONFIG_ROOT, {'station40': 'http://10.0.0.20:8780'}, 'station40', '张三',
                                 poster=poster, board='http://10.0.0.9:8766')
        self.assertEqual(result['pushed']['recipe']['version'], 6)
        self.assertIsNone(result['board'])
        self.assertIn('看板', result['boardError'])

    def test_a_version_orin_already_has_with_other_content_tells_to_publish_again(self):
        """Orin 上已有同名版本但内容不同（例如别处同步过）：提示在 PC 发布下一个版本。"""
        def poster(url, **kwargs):
            raise ValueError('oil-tank-station40-reference v4 已存在且内容不同，已发布的版本不能改')
        with mock.patch.object(connections, 'upload_edge_video', return_value={'exists': True}):
            with self.assertRaisesRegex(ValueError, '发布下一个版本'):
                deploy.push(app.configs.CONFIG_ROOT, {'station40': 'http://10.0.0.20:8780'}, 'station40', '张三',
                           poster=poster)

    def test_without_a_board_address_only_the_edge_is_sent(self):
        with mock.patch.object(connections, 'upload_edge_video', return_value={'exists': True}):
            result = deploy.push(app.configs.CONFIG_ROOT, {'station40': 'http://10.0.0.20:8780'}, 'station40', '张三',
                                 poster=self.poster)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual((result['board'], result['boardError']), (None, None))


class WorkorderTest(unittest.TestCase):
    def setUp(self):
        self.configs = app.configs.CONFIG_ROOT
        self.station = json.loads((Path(self.configs) / 'stations' / 'station40.json').read_text(encoding='utf-8'))
        self.edges = {'station40': 'http://10.0.0.20:8780'}

    def test_defaults_to_the_station_deployed_versions(self):
        body = workorders.payload(self.station, {'number': 'WO-7', 'product': '油箱A', 'by': '张三'})
        self.assertEqual(body['recipe'], self.station['deploy']['recipe'])
        self.assertEqual(body['binding'], self.station['deploy']['binding'])
        self.assertEqual((body['number'], body['product'], body['by']), ('WO-7', '油箱A', '张三'))

    def test_rejects_missing_fields_and_unpublished_versions(self):
        with self.assertRaises(ValueError):
            workorders.payload(self.station, {'by': '张三'})
        with self.assertRaises(ValueError):
            workorders.payload(self.station, {'number': 'WO-7'})
        with self.assertRaises(ValueError):
            workorders.payload(self.station, {'number': 'WO-7', 'by': '张三',
                                              'recipe': {'id': self.station['deploy']['recipe']['id'],
                                                         'version': 999}})
        with self.assertRaises(ValueError):
            workorders.payload(self.station, {'number': 'WO-7', 'by': '张三', 'recipe': {'id': '../x', 'version': 1}})

    def test_dispatch_posts_to_the_edge_workorder_route(self):
        edge = FakeEdge()
        result = workorders.dispatch(self.configs, self.edges, 'station40', {'number': 'WO-7', 'by': '张三'},
                                     token='secret', poster=edge)
        self.assertEqual(edge.calls[0]['url'], 'http://10.0.0.20:8780/api/edge/stations/station40/workorder')
        self.assertEqual(edge.calls[0]['token'], 'secret')
        self.assertEqual(result['sent']['number'], 'WO-7')
        self.assertEqual(result['edge']['workorder']['number'], 'WO-1')

    def test_dispatch_needs_a_configured_edge(self):
        with self.assertRaises(ValueError):
            workorders.dispatch(self.configs, {}, 'station40', {'number': 'WO-7', 'by': '张三'},
                                poster=FakeEdge())

    def test_fetch_reads_the_current_workorder(self):
        with mock.patch.object(workorders, 'get',
                               lambda url, token=None, timeout=10: {'current': {'number': 'WO-7'}, 'history': [],
                                                                    'operator': None}):
            self.assertEqual(workorders.fetch('http://x', 'station40')['current']['number'], 'WO-7')


class ModelLibraryTest(unittest.TestCase):
    """模型库下发：只把权重送到 Orin 的模型库并记录转换状态，不绑定任何工位。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.weights = self.tmp / 'detector.pt'
        self.weights.write_bytes(b'fake-weights')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_payload_carries_sha256_and_base64(self):
        body = model_dispatch.payload(self.weights, '李四', '首版', task='detect', imgsz=960)
        self.assertEqual(body['filename'], 'detector.pt')
        self.assertEqual(body['sha256'], hashlib.sha256(b'fake-weights').hexdigest())
        self.assertEqual(base64.b64decode(body['contentBase64']), b'fake-weights')
        self.assertEqual((body['by'], body['note'], body['task'], body['imgsz']), ('李四', '首版', 'detect', 960))

    def test_resolve_only_accepts_pt_files(self):
        self.assertEqual(model_dispatch.resolve(self.tmp, 'detector.pt'), self.weights)
        for bad in ('detector.onnx', 'missing.pt', ''):
            with self.assertRaises(ValueError):
                model_dispatch.resolve(self.tmp, bad)

    def test_dispatch_posts_weights_to_the_model_library_and_records_the_state(self):
        edge = FakeEdge(reply={'model': {'sha256': 'x', 'state': 'queued', 'filename': 'detector.pt',
                                         'task': 'detect', 'kind': 'detector', 'imgsz': 640, 'engines': []}})
        result = model_dispatch.dispatch(self.tmp, self.tmp / 'data', 'http://10.0.0.20:8780', 'detector.pt',
                                         '李四', poster=edge)
        self.assertEqual(edge.calls[0]['url'], 'http://10.0.0.20:8780/api/edge/models')
        self.assertEqual(edge.calls[0]['payload']['sha256'], result['sha256'])
        self.assertEqual(result['model']['state'], 'queued')
        saved = model_dispatch.annotate([{'sha256': result['sha256']}], self.tmp / 'data')[0]
        self.assertEqual(saved['conversions']['http://10.0.0.20:8780']['state'], 'queued')
        self.assertEqual(saved['converted'], [], '排队还不算转换成功')

    def test_converted_models_are_listed_by_edge(self):
        edge = 'http://10.0.0.20:8780'
        model_dispatch.record('s' * 64, self.tmp, path='a.pt', name='a', url=edge, model={'state': 'done'})
        entry = model_dispatch.annotate([{'sha256': 's' * 64}], self.tmp)[0]
        self.assertEqual(entry['converted'], [edge])

    def test_targets_list_each_edge_once(self):
        class Edges:
            def station_ids(self):
                return ['station40', 'station41', 'station42']

            def get(self, station_id):
                return {'station40': 'http://a:8780', 'station41': 'http://a:8780'}.get(station_id)

        self.assertEqual(model_dispatch.targets(Edges()), [{'url': 'http://a:8780',
                                                             'stations': ['station40', 'station41']}])

    def test_probe_reports_online_and_offline(self):
        def ok(url, token=None, timeout=None):
            self.assertEqual(url, 'http://a:8780/api/edge/version')
            return {'version': '1'}

        def down(url, token=None, timeout=None):
            raise ValueError('连不上 Orin')

        online = model_dispatch.probe('http://a:8780', fetch=ok)
        self.assertTrue(online['online'])
        self.assertIn('latencyMs', online)
        offline = model_dispatch.probe('http://a:8780', fetch=down)
        self.assertEqual((offline['online'], offline['error']), (False, '连不上 Orin'))

    def test_match_remote_uses_sha_then_onnx_sha_then_name(self):
        model = {'sha256': 'a' * 64, 'onnxSha256': 'b' * 64, 'name': 'nut'}
        remote = [{'sha256': 'c' * 64, 'name': 'other'},
                  {'sha256': 'b' * 64, 'onnxSha256': 'b' * 64, 'name': 'manual', 'files': {'pt': False, 'onnx': True}},
                  {'sha256': 'a' * 64, 'name': 'nut'}]
        self.assertEqual(model_dispatch.match_remote(model, remote)['sha256'], 'a' * 64)
        only_onnx = {'sha256': 'd' * 64, 'onnxSha256': 'b' * 64, 'name': 'nut'}
        self.assertEqual(model_dispatch.match_remote(only_onnx, remote)['name'], 'manual')
        by_name = {'sha256': 'e' * 64, 'name': 'other'}
        self.assertEqual(model_dispatch.match_remote(by_name, remote)['name'], 'other')

    def test_sync_target_records_manually_copied_files(self):
        models = [{'path': 'models/nut.pt', 'name': 'nut', 'sha256': 'a' * 64, 'onnxSha256': 'b' * 64},
                  {'path': 'models/pen.pt', 'name': 'pen', 'sha256': 'c' * 64}]
        remote = [{'sha256': 'a' * 64, 'name': 'nut', 'state': 'files', 'manual': True,
                   'files': {'pt': True, 'onnx': False, 'engine': False}},
                  {'sha256': 'x' * 64, 'onnxSha256': 'b' * 64, 'name': 'only-onnx', 'state': 'onnx',
                   'manual': True, 'files': {'pt': False, 'onnx': True, 'engine': False}}]

        def fetch(url, token=None, timeout=None):
            self.assertEqual(url, 'http://10.0.0.20:8780/api/edge/models')
            return {'models': remote}

        result = model_dispatch.sync_target(self.tmp, 'http://10.0.0.20:8780', models, fetch=fetch)
        self.assertEqual((result['online'], result['matched']), (True, 1))
        saved = model_dispatch.annotate(models, self.tmp)
        nut = next(m for m in saved if m['name'] == 'nut')
        self.assertEqual(nut['conversions']['http://10.0.0.20:8780']['state'], 'files')
        self.assertEqual(nut['conversions']['http://10.0.0.20:8780']['files']['pt'], True)
        self.assertEqual(nut['converted'], [], '手动拷贝还没转换不算已转好')
        pen = next(m for m in saved if m['name'] == 'pen')
        self.assertEqual(pen['conversions'], {}, '没在 Orin 上、也没记录过的模型不凭空列出目标')

    def test_sync_target_explicit_refresh_marks_missing(self):
        models = [{'path': 'models/pen.pt', 'name': 'pen', 'sha256': 'c' * 64}]
        result = model_dispatch.sync_target(self.tmp, 'http://10.0.0.20:8780', models,
                                            fetch=lambda *a, **k: {'models': []}, record_missing=True)
        self.assertEqual(result['results'][0]['state'], 'missing')
        saved = model_dispatch.annotate(models, self.tmp)[0]
        self.assertEqual(saved['conversions']['http://10.0.0.20:8780']['state'], 'missing')

    def test_unreachable_edge_does_not_leave_stale_converting_state(self):
        """Orin 连不上时，排队/转换中的记录改成“连不上”；已转好的仍保留，不能因为离线从对象下拉里消失。"""
        down, up = 'http://10.0.0.20:8780', 'http://10.0.0.21:8780'
        sha = 'a' * 64
        model_dispatch.record(sha, self.tmp, path='models/nut.pt', name='nut', url=down,
                              model={'state': 'running', 'files': {'pt': True, 'engine': False}})
        model_dispatch.record(sha, self.tmp, path='models/nut.pt', name='nut', url=up,
                              model={'state': 'done', 'files': {'pt': True, 'engine': True}})

        def fetch(url, token=None, timeout=None):
            raise ValueError(f'连不上 Orin {down}：连接超时')

        result = model_dispatch.sync_targets(self.tmp, [down], [{'sha256': sha, 'path': 'models/nut.pt'}],
                                             fetch=fetch, timeout=0.1)
        self.assertEqual((result[0]['online'], result[0]['edge']), (False, down))
        entry = model_dispatch.annotate([{'sha256': sha}], self.tmp)[0]
        self.assertEqual(entry['conversions'][down]['state'], 'unknown')
        self.assertIn('连接超时', entry['conversions'][down]['error'])
        self.assertEqual(entry['conversions'][up]['state'], 'done')
        self.assertEqual(entry['converted'], [up], '已转好的目标在离线时仍算可选')

    def test_trigger_convert_posts_and_records_the_state(self):
        edge = FakeEdge(reply={'model': {'sha256': 'a' * 64, 'state': 'queued', 'filename': 'nut.pt',
                                         'files': {'pt': True, 'onnx': False, 'engine': False}, 'manual': True}})
        model = {'path': 'models/nut.pt', 'name': 'nut', 'sha256': 'a' * 64, 'onnxSha256': 'b' * 64}
        result = model_dispatch.trigger_convert(self.tmp, 'http://10.0.0.20:8780', model, poster=edge)
        self.assertEqual(edge.calls[0]['url'], 'http://10.0.0.20:8780/api/edge/models/convert')
        self.assertEqual(edge.calls[0]['payload']['sha256'], 'a' * 64)
        self.assertEqual(result['model']['state'], 'queued')
        saved = model_dispatch.annotate([model], self.tmp)[0]
        self.assertEqual(saved['conversions']['http://10.0.0.20:8780']['state'], 'queued')

    def test_probe_without_station_just_checks_reachability(self):
        from app.station import connections
        result = connections.probe('http://10.0.0.20:8780', '', fetch=lambda *a, **k: {'stations': []})
        self.assertEqual((result['ok'], result['message'], result['hasStation']), (True, '连接正常', None))

    def test_rename_edge_moves_conversion_records_to_the_new_address(self):
        """目标 Orin 改 IP：model_dispatch 里旧地址的记录迁到新地址，模型页/下发跟着新地址。"""
        model_dispatch.record('a' * 64, self.tmp, url='http://10.0.0.20:8780',
                              model={'state': 'done', 'engines': [{'imgsz': 640}]})
        moved = model_dispatch.rename_edge(self.tmp, 'http://10.0.0.20:8780', 'http://10.0.0.30:8780')
        self.assertEqual(moved, 1)
        targets = model_dispatch._read(self.tmp)['a' * 64]['targets']
        self.assertEqual(list(targets), ['http://10.0.0.30:8780'])
        self.assertEqual((targets['http://10.0.0.30:8780']['state'], targets['http://10.0.0.30:8780']['edge']),
                         ('done', 'http://10.0.0.30:8780'))
        self.assertEqual(model_dispatch.rename_edge(self.tmp, 'http://10.0.0.30:8780', 'http://10.0.0.30:8780/'), 0)

    def test_prune_targets_drops_addresses_no_longer_configured(self):
        model_dispatch.record('a' * 64, self.tmp, url='http://10.0.0.20:8780', model={'state': 'done'})
        model_dispatch.record('a' * 64, self.tmp, url='http://10.0.0.99:8780', model={'state': 'done'})
        removed = model_dispatch.prune_targets(self.tmp, ['http://10.0.0.20:8780'])
        self.assertEqual(removed, 1)
        targets = model_dispatch._read(self.tmp)['a' * 64]['targets']
        self.assertEqual(list(targets), ['http://10.0.0.20:8780'])
        self.assertEqual(model_dispatch.prune_targets(self.tmp, []), 0, '没配置边缘端时不清理历史记录')

    def test_annotate_fills_kind_from_converted_target(self):
        model = {'path': 'models/nut.pt', 'name': 'nut', 'sha256': 'a' * 64, 'kind': None}
        model_dispatch.record('a' * 64, self.tmp, url='http://10.0.0.20:8780',
                              model={'state': 'done', 'kind': 'detector', 'engines': []})
        self.assertEqual(model_dispatch.annotate([model], self.tmp)[0]['kind'], 'detector')


class ReportStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = records.ReportStore(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_records_and_exceptions(self):
        self.store.append('station40', 'deploy', True, '张三', {'recipe': 5})
        self.store.append('station40', 'model', False, '李四', 'detector.pt', error='ValueError: 指纹不符')
        self.store.append('station41', 'workorder', True, '张三', {'number': 'WO-9'})
        self.assertEqual(len(self.store.events()), 3)
        self.assertEqual(len(self.store.events(station_id='station40')), 2)
        self.assertEqual(len(self.store.events(kind='model')), 1)
        exceptions = self.store.events(ok=False)
        self.assertEqual([e['error'] for e in exceptions], ['ValueError: 指纹不符'])
        report = records.summarize(self.store.events())
        self.assertEqual(report['totals'], {'total': 3, 'ok': 2, 'failed': 1})
        kinds = {r['key']: r for r in report['byKind']}
        self.assertEqual(kinds['model']['failRate'], 1.0)
        self.assertEqual(len(report['exceptions']), 1)

    def test_rejects_unknown_kind_and_bad_time(self):
        with self.assertRaises(ValueError):
            self.store.append('station40', 'synthetic', True)
        with self.assertRaises(ValueError):
            self.store.events(start='yesterday')

    def test_time_window(self):
        self.store.append('station40', 'deploy', True, '张三')
        self.assertEqual(len(self.store.events(start='2000-01-01T00:00:00+08:00')), 1)
        self.assertEqual(len(self.store.events(end='2000-01-01T00:00:00+08:00')), 0)


class EdgeSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / 'connections.json'

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_saved_address_wins_over_startup_default(self):
        settings = connections.EdgeSettings(self.path, {'station40': 'http://10.0.0.20:8780'})
        self.assertEqual(settings.get('station40'), 'http://10.0.0.20:8780')
        self.assertEqual(settings.source('station40'), '启动参数')
        settings.set('station40', 'http://192.168.1.20:8780/')
        self.assertEqual(settings.get('station40'), 'http://192.168.1.20:8780')
        self.assertEqual(settings.source('station40'), '页面配置')
        self.assertEqual(connections.EdgeSettings(self.path).get('station40'), 'http://192.168.1.20:8780')
        settings.clear('station40')
        self.assertEqual(settings.get('station40'), 'http://10.0.0.20:8780')

    def test_rejects_bad_addresses(self):
        settings = connections.EdgeSettings(self.path)
        for bad in ('', '192.168.1.20:8780', 'ftp://x', 'http://x:8780/api', 'http://'):
            with self.assertRaises(ValueError):
                settings.set('station40', bad)
        with self.assertRaises(ValueError):
            settings.require('station40')


class EdgeProbeTest(unittest.TestCase):
    def test_unreachable_edge_reports_reason_instead_of_raising(self):
        def refuse(url, token=None, timeout=5):
            raise ValueError('连不上 Orin http://10.0.0.20:8780：目标端口拒绝连接')
        result = connections.probe('http://10.0.0.20:8780', 'station40', fetch=refuse)
        self.assertFalse(result['ok'])
        self.assertIn('拒绝连接', result['error'])

    def test_invalid_address_is_reported(self):
        result = connections.probe('10.0.0.20', 'station40')
        self.assertFalse(result['ok'])
        self.assertIn('http://', result['error'])

    def test_reports_whether_the_station_exists(self):
        found = {'stations': [{'id': 'station40', 'deploy': {'recipe': {'id': 'oil-tank', 'version': 6}},
                               'errors': []}]}
        ok = connections.probe('http://10.0.0.20:8780/', 'station40', fetch=lambda url, token=None, timeout=5: found)
        self.assertTrue(ok['ok'])
        self.assertTrue(ok['hasStation'])
        self.assertEqual(ok['deploy']['recipe']['version'], 6)
        missing = connections.probe('http://10.0.0.20:8780', 'station41', fetch=lambda url, token=None, timeout=5: found)
        self.assertFalse(missing['hasStation'])
        self.assertIn('station40', missing['stations'])
        other = connections.probe('http://10.0.0.20:8780', 'station40',
                            fetch=lambda url, token=None, timeout=5: {'hello': 'world'})
        self.assertTrue(other['ok'])
        self.assertIsNone(other['hasStation'])


class DispatchApiTest(unittest.TestCase):
    """路由层：下发结果要落到 platform_data，并出现在异常与报表里。"""

    def setUp(self):
        from fastapi.testclient import TestClient
        from app import api
        from app.storage import Store
        self.tmp = Path(tempfile.mkdtemp())
        self.app_module = api
        self.app = api.create_app(Store(self.tmp), configs=app.configs.CONFIG_ROOT, start_worker=False,
                                  edges={'station40': 'http://edge:8780'})
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        shutil.rmtree(self.tmp)

    def test_edge_address_can_be_set_and_cleared_from_the_page(self):
        listed = self.client.get('/api/stations').json()['stations'][0]
        self.assertEqual((listed['edgeUrl'], listed['edgeSource']), ('http://edge:8780', '启动参数'))
        response = self.client.put('/api/stations/station40/edge', json={'url': 'http://192.168.1.21:8780'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['source'], '页面配置')
        self.assertEqual(self.client.get('/api/stations').json()['stations'][0]['edgeUrl'],
                         'http://192.168.1.21:8780')
        bad = self.client.put('/api/stations/station40/edge', json={'url': '192.168.1.21'})
        self.assertEqual(bad.status_code, 400)
        cleared = self.client.delete('/api/stations/station40/edge')
        self.assertEqual(cleared.json(), {'url': 'http://edge:8780', 'source': '启动参数'})

    def test_standalone_edge_can_be_added_edited_and_removed(self):
        """边缘端管理可以新增不绑定工位的边缘端：保存后出现在列表与模型上传目标里，可改可删。"""
        created = self.client.post('/api/edges', json={'name': '2号边缘端', 'url': 'http://192.168.1.40:8780',
                                                       'note': '备用'})
        self.assertEqual(created.status_code, 200, created.text)
        row = created.json()
        self.assertTrue(row['standalone'])
        self.assertEqual((row['stationName'], row['url'], row['source']),
                         ('2号边缘端', 'http://192.168.1.40:8780', '页面配置'))
        edge_id = row['station']
        listed = self.client.get('/api/edges').json()['edges']
        self.assertIn(edge_id, [r['station'] for r in listed])
        with mock.patch.object(model_dispatch, 'probe', return_value={'online': True, 'latencyMs': 1}):
            targets = self.client.get('/api/models/orin-targets').json()['targets']
        self.assertIn('http://192.168.1.40:8780', [t['url'] for t in targets])
        with mock.patch('app.station.connections.probe',
                        return_value={'ok': True, 'url': row['url'], 'latencyMs': 2, 'message': '连接正常'}) as probed:
            tested = self.client.post(f'/api/edges/{edge_id}/test', json={})
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(probed.call_args.args[1], '', '独立边缘端测试不检查工位')
        updated = self.client.put(f'/api/edges/{edge_id}', json={'name': '2号边缘端v2',
                                                                 'url': 'http://192.168.1.41:8780'})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual((updated.json()['stationName'], updated.json()['url']),
                         ('2号边缘端v2', 'http://192.168.1.41:8780'))
        removed = self.client.delete(f'/api/edges/{edge_id}')
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertIsNone(removed.json())
        self.assertNotIn(edge_id, [r['station'] for r in self.client.get('/api/edges').json()['edges']])
        bad_name = self.client.post('/api/edges', json={'name': '', 'url': 'http://192.168.1.42:8780'})
        self.assertEqual(bad_name.status_code, 400)
        bad_url = self.client.post('/api/edges', json={'name': 'x', 'url': '192.168.1.42'})
        self.assertEqual(bad_url.status_code, 400)

    def test_changing_edge_address_moves_model_conversion_records(self):
        """在页面/边缘端管理里改目标 Orin 地址后，模型转换记录迁到新地址，模型卡片不再指向旧 IP。"""
        model_dispatch.record('b' * 64, self.tmp, url='http://edge:8780',
                              model={'state': 'done', 'engines': [{'imgsz': 640}]})
        response = self.client.put('/api/edges/station40', json={'url': 'http://192.168.1.30:8780', 'name': '1号边缘端'})
        self.assertEqual(response.status_code, 200, response.text)
        targets = model_dispatch._read(self.tmp)['b' * 64]['targets']
        self.assertEqual(list(targets), ['http://192.168.1.30:8780'])
        self.assertEqual(targets['http://192.168.1.30:8780']['state'], 'done')

    def test_edge_access_info_is_saved_and_listed(self):
        saved = self.client.put('/api/edges/station40', json={'url': 'http://192.168.1.22:8780',
                                                              'name': '1号边缘端', 'token': 'abc', 'note': '机柜A'})
        self.assertEqual(saved.status_code, 200, saved.text)
        row = saved.json()
        self.assertEqual((row['name'], row['token'], row['note']), ('1号边缘端', 'abc', '机柜A'))
        found = next(r for r in self.client.get('/api/edges').json()['edges'] if r['station'] == 'station40')
        self.assertEqual((found['url'], found['source']), ('http://192.168.1.22:8780', '页面配置'))
        # 工位页只改地址时，页面里填的名称与令牌不会被清空。
        self.client.put('/api/stations/station40/edge', json={'url': 'http://192.168.1.23:8780'})
        found = next(r for r in self.client.get('/api/edges').json()['edges'] if r['station'] == 'station40')
        self.assertEqual((found['name'], found['token']), ('1号边缘端', 'abc'))
        cleared = self.client.delete('/api/edges/station40')
        self.assertEqual(cleared.json()['source'], '启动参数')

    def test_camera_catalog_crud(self):
        created = self.client.post('/api/cameras', json={'name': '1号海康', 'source': {
            'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@1.2.3.4:554/x', 'credentials': 'HIK_S40'}})
        self.assertEqual(created.status_code, 200, created.text)
        camera = created.json()
        self.assertEqual(camera['name'], '1号海康')
        self.assertEqual([c['id'] for c in self.client.get('/api/cameras').json()['cameras']], [camera['id']])
        # 无效相机源（非 rtsp 地址）被拒绝，不落盘。
        bad = self.client.post('/api/cameras', json={'name': 'x', 'source': {'kind': 'rtsp', 'url': 'http://x'}})
        self.assertEqual(bad.status_code, 400)
        removed = self.client.delete(f'/api/cameras/{camera["id"]}')
        self.assertEqual(removed.json()['cameras'], [])

    def test_edge_address_works_without_startup_argument(self):
        from fastapi.testclient import TestClient
        from app import api
        from app.configs import CONFIG_ROOT
        from app.storage import Store
        service = api.create_app(Store(self.tmp), configs=CONFIG_ROOT, start_worker=False)
        with TestClient(service) as client:
            self.assertFalse(client.get('/api/stations').json()['stations'][0]['edge'])
            client.put('/api/stations/station40/edge', json={'url': 'http://10.1.1.9:8780'})
            self.assertTrue(client.get('/api/stations').json()['stations'][0]['edge'])

    def test_workorder_success_is_recorded(self):
        with mock.patch.object(workorders, 'dispatch', return_value={'sent': {'number': 'WO-1'},
                                                                     'edge': {'workorder': {'number': 'WO-1'}}}):
            response = self.client.post('/api/stations/station40/workorder',
                                        json={'number': 'WO-1', 'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        events = self.client.get('/api/reports/dispatch').json()
        self.assertEqual(events['totals'], {'total': 1, 'ok': 1, 'failed': 0})
        self.assertEqual(events['byKind'][0]['key'], 'workorder')

    def test_orin_targets_list_each_address_once(self):
        """模型页上传时选的目标 Orin：按已配置地址去重，附上工位与在线状态（在线/离线都给提示）。"""
        with mock.patch.object(model_dispatch, 'probe', return_value={'online': True, 'latencyMs': 12}):
            targets = self.client.get('/api/models/orin-targets').json()['targets']
        self.assertEqual(targets, [{'url': 'http://edge:8780', 'stations': ['station40'],
                                    'online': True, 'latencyMs': 12}])
        with mock.patch.object(model_dispatch, 'probe', return_value={'online': False, 'error': '连不上'}):
            offline = self.client.get('/api/models/orin-targets').json()['targets']
        self.assertEqual((offline[0]['online'], offline[0]['error']), (False, '连不上'))

    def test_model_conversions_read_back_from_the_edge(self):
        """转好的状态记在 platform_data，随 /api/models 一起给模型页；读不到时按缺模型处理。"""
        def fake_sync(root, url, models, token=None, fetch=None, timeout=5, record_missing=False):
            return {'edge': url, 'online': True, 'matched': len(models), 'remote': len(models),
                    'results': [{'path': m['path'], 'sha256': m.get('sha256'), 'state': 'done',
                                 'engines': [{'imgsz': 640}]} for m in models]}

        with mock.patch.object(model_dispatch, 'sync_target', side_effect=fake_sync):
            response = self.client.post('/api/models/conversions', json={'edge': 'http://edge:8780'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(m['state'] == 'done' for m in response.json()['models']))

    def test_convert_model_on_edge_route(self):
        """卡片上的“触发转换”走 /api/models/convert：把模型信息发给目标 Orin 并记下排队状态。"""
        with mock.patch.object(model_dispatch, 'trigger_convert',
                               return_value={'edge': 'http://edge:8780',
                                             'model': {'state': 'queued', 'filename': 'a.pt'}}) as sent:
            response = self.client.post('/api/models/convert',
                                        json={'weights': 'models/parts/fit/weights/last.pt',
                                              'edge': 'http://edge:8780'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['model']['state'], 'queued')
        sent.assert_called_once()

    def test_workorders_list_marks_missing_edge(self):
        rows = self.client.get('/api/workorders').json()['workorders']
        self.assertEqual(rows[0]['station'], 'station40')
        self.assertTrue(rows[0]['edge'])
        with mock.patch.object(workorders, 'fetch', return_value={'current': None, 'history': [], 'operator': None}):
            rows = self.client.get('/api/workorders').json()['workorders']
        self.assertEqual(rows[0]['current'], None)

    def test_board_address_can_be_saved_from_the_page(self):
        self.assertEqual(self.client.get('/api/settings/board').json(), {'url': None, 'source': None})
        saved = self.client.put('/api/settings/board', json={'url': 'http://10.0.0.9:8766/'})
        self.assertEqual(saved.json(), {'url': 'http://10.0.0.9:8766', 'source': '页面配置',
                                        'saved': 'http://10.0.0.9:8766'})
        self.assertEqual(self.client.put('/api/settings/board', json={'url': 'x'}).status_code, 400)
        self.assertEqual(self.client.delete('/api/settings/board').json(), {'url': None, 'source': None})

    def test_pushing_a_new_published_version_passes_the_target(self):
        """工位页“下发新版本”指定目标版本，而不是再发一次当前上线版本。"""
        target = {'recipe': {'id': 'oil-tank', 'version': 7},
                  'binding': {'id': 'oil-tank-station40-reference', 'version': 4}}
        result = {'pushed': target, 'edge': {'station': {'id': 'station40'}}, 'board': None, 'boardError': None}
        with mock.patch.object(deploy, 'push', return_value=result) as pushed:
            response = self.client.post('/api/stations/station40/push', json={'by': '张三', 'target': target})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(pushed.call_args.kwargs['target'], target)

    def test_board_failure_of_a_push_becomes_an_exception(self):
        result = {'pushed': {'recipe': {'id': 'oil-tank', 'version': 6},
                             'binding': {'id': 'oil-tank-station40-reference', 'version': 3}},
                  'edge': {'station': {'id': 'station40'}}, 'board': None, 'boardError': '连不上看板'}
        with mock.patch.object(deploy, 'push', return_value=result):
            response = self.client.post('/api/stations/station40/push', json={'by': '张三'})
        self.assertEqual(response.status_code, 200, response.text)
        exceptions = self.client.get('/api/exceptions').json()['exceptions']
        self.assertIn('board', [e['kind'] for e in exceptions])

    def test_live_status_and_control_go_through_the_route(self):
        """页面上的实时运行状态与控制指令都送到 Orin，停止的意图留在本机。"""
        with mock.patch.object(control, 'DATA', self.tmp), \
                mock.patch.object(control, 'get', return_value={'state': 'running'}), \
                mock.patch.object(control, 'post', return_value={'state': 'stopped'}) as posted:
            live = self.client.get('/api/stations/station40/live')
            stopped = self.client.post('/api/stations/station40/control', json={'action': 'stop', 'by': '张三'})
            wanted = control.intent('station40')
        self.assertEqual(live.json(), {'state': 'running'})
        self.assertEqual(stopped.status_code, 200, stopped.text)
        self.assertEqual(wanted, 'stopped')
        self.assertEqual(posted.call_args[0][0], 'http://edge:8780/api/edge/stations/station40/live/stop')


if __name__ == '__main__':
    unittest.main()
