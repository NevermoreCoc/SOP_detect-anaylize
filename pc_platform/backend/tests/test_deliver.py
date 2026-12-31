"""PC 把已发布的工艺与绑定下发到 Orin：只传版本内容与上线指针，失败不改本地状态。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import app.configs

STATION = 'station40'
# 本机已登记且存在的录像：把临时工位固定成录像源，验证录像同步不依赖现场当前选的是相机还是录像
VIDEO = 'c07fb4fcc465a15d2f1c2af7caa536912fac34790b5fdbbb38dd7fdcd6a95a08'


class DeliverTests(unittest.TestCase):
    def setUp(self):
        from app.api import create_app
        from app.storage import Store
        self.tmp = tempfile.TemporaryDirectory()
        self.configs = Path(self.tmp.name) / 'configs'
        for kind in ('stations', 'recipes', 'bindings'):
            shutil.copytree(app.configs.CONFIG_ROOT / kind, self.configs / kind)
        path = self.configs / 'stations' / f'{STATION}.json'
        station = json.loads(path.read_text(encoding='utf-8'))
        station['source'] = {'kind': 'file', 'video': VIDEO, 'loop': True}
        path.write_text(json.dumps(station, ensure_ascii=False, indent=2), encoding='utf-8')
        self.sent = []

        def poster(url, **kwargs):
            self.sent.append((url, kwargs))
            return {'deploy': kwargs['payload']['recipe'], 'written': []}

        self.poster = poster
        self.app = create_app(Store(Path(self.tmp.name) / 'data'), configs=self.configs, start_worker=False,
                              edges={STATION: 'http://127.0.0.1:8780'}, edge_token='secret')
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_station_list_shows_deploy_and_edge(self):
        rows = self.client.get('/api/stations').json()['stations']
        row = next(r for r in rows if r['id'] == STATION)
        self.assertEqual(row['name'], '40工位 · 油箱组件')
        self.assertTrue(row['edge'])
        self.assertEqual(row['deploy']['recipe']['id'], 'oil-tank')
        self.assertEqual(row['errors'], [])

    def test_push_sends_the_published_pair(self):
        from unittest.mock import patch
        with patch('app.station.deploy.post', new=self.poster), \
                patch('app.station.connections.upload_edge_video', return_value={'exists': True}):
            refused = self.client.post(f'/api/stations/{STATION}/push', json={'by': ''})
            self.assertEqual(refused.status_code, 400)
            done = self.client.post(f'/api/stations/{STATION}/push', json={'by': '工艺B', 'note': '换型'})
        self.assertEqual(done.status_code, 200, done.text)
        url, kwargs = self.sent[-1]
        self.assertEqual(url, f'http://127.0.0.1:8780/api/edge/stations/{STATION}/config')
        self.assertEqual(kwargs['token'], 'secret')
        self.assertEqual(kwargs['payload']['by'], '工艺B')
        self.assertEqual(kwargs['payload']['station']['id'], STATION)
        self.assertNotIn('deploy', kwargs['payload']['station'])
        self.assertEqual(kwargs['payload']['station']['name'], '40工位 · 油箱组件')
        recipe = app.configs.load('recipes', 'oil-tank', None, self.configs)
        binding = app.configs.load('bindings', 'oil-tank-station40-reference', None, self.configs)
        self.assertEqual(kwargs['payload']['recipe']['version'], recipe['version'])
        self.assertEqual(kwargs['payload']['binding']['version'], binding['version'])
        self.assertEqual(done.json()['pushed'],
                         {'recipe': {'id': 'oil-tank', 'version': recipe['version']},
                          'binding': {'id': 'oil-tank-station40-reference', 'version': binding['version']}})

    def test_push_uses_the_board_target_and_syncs_the_pc_pointer(self):
        from app.station import stations
        from unittest.mock import patch
        target = {'recipe': {'id': 'oil-tank', 'version': 5},
                  'binding': {'id': 'oil-tank-station40-reference', 'version': 3}}
        with patch('app.station.deploy.post', new=self.poster), \
                patch('app.station.connections.upload_edge_video', return_value={'exists': True}):
            done = self.client.post(f'/api/stations/{STATION}/push',
                                    json={'by': '工艺B', 'note': '看板指定版本', 'target': target})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.sent[-1][1]['payload']['recipe']['version'], 5)
        self.assertEqual(done.json()['pushed'], target)
        self.assertEqual(stations.load(STATION, self.configs)['deploy'], target)

    def test_failed_edge_push_does_not_move_the_pc_pointer(self):
        from app.station import stations
        from unittest.mock import patch
        original = stations.load(STATION, self.configs)['deploy']
        target = {'recipe': {'id': 'oil-tank', 'version': 5}, 'binding': original['binding']}
        with patch('app.station.deploy.post', side_effect=ValueError('Orin 不可达')), \
                patch('app.station.connections.upload_edge_video', return_value={'exists': True}):
            response = self.client.post(f'/api/stations/{STATION}/push', json={'by': '工艺B', 'target': target})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(stations.load(STATION, self.configs)['deploy'], original)

    def test_edge_failure_still_syncs_board_and_video(self):
        from unittest.mock import patch
        self.client.put('/api/settings/board', json={'url': 'http://127.0.0.1:8766'})
        def poster(url, **kwargs):
            if '/api/edge/' in url:
                raise ValueError('Orin 不可达')
            self.sent.append((url, kwargs))
            return {'written': []}
        with patch('app.station.deploy.post', new=poster), \
                patch('app.station.connections.protocol.post', new=poster), \
                patch('app.station.connections.upload_edge_video', return_value={'exists': True}), \
                patch('app.station.connections.upload_video', return_value={'sha': 'x', 'exists': True}) as upload:
            response = self.client.post(f'/api/stations/{STATION}/push', json={'by': '工艺B'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('已同步看板', response.json()['error'])
        self.assertTrue(any('/api/board/stations/' in url for url, _ in self.sent))
        upload.assert_called_once()

    def test_push_needs_a_configured_orin(self):
        from unittest.mock import patch
        with patch('app.station.deploy.post', new=self.poster), \
                patch('app.station.connections.upload_edge_video', return_value={'exists': True}):
            response = self.client.post(f'/api/stations/{STATION}/push', json={'by': '工艺B'})
            self.assertEqual(response.status_code, 200)
            unknown = self.client.post('/api/stations/nope/push', json={'by': '工艺B'})
        self.assertEqual(unknown.status_code, 400)
        self.assertIn('没有配置边缘端地址', unknown.json()['error'])
        self.assertEqual(len(self.sent), 1)


class BoardPayloadTests(unittest.TestCase):
    def test_file_source_carries_pc_local_video_path(self):
        from app.station import deploy
        body = {'station': {'source': {'kind': 'file',
                                       'video': 'c588fdcebca03d91538302f7eb562f3dfeebe79c038c047a239cb80eea1b675a'}}}
        enriched = deploy.board_payload(body)
        self.assertTrue(enriched['station']['source']['videoPath'].endswith('40工位油箱组件.mp4'))
        self.assertNotIn('videoPath', body['station']['source'])


if __name__ == '__main__':
    unittest.main()
