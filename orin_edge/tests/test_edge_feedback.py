"""PC 下发操作的反馈：服务端日志、事件总线推送、接口响应摘要。

覆盖换型下发、工单、操作员、本机上线切换与控制指令；事件用与看板上报相同的 sink
接口接收，确认本机 SSE / WebSocket 与看板都能看到结果。夹具是临时目录里的配置副本。
"""
import shutil
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import edge.tools.config
from edge.main import create_edge_app
from edge.runtime.events import EventHub

STATION = 'station40'


class Sink:
    """事件 sink：与 edge/reporting/uplink.py 的 StationUplink 同接口，只记录不下发。"""

    def __init__(self):
        self.events = []

    def on_event(self, event):
        self.events.append(event)

    def on_jpeg(self, data):
        pass


class FakeLive:
    """只实现接口用到的运行时能力：事件总线、状态、重载、控制。"""

    def __init__(self):
        self.hubs, self.reloaded = {}, []
        self.sink = Sink()
        self.hub(STATION).add_sink(self.sink)

    def hub(self, station_id):
        return self.hubs.setdefault(station_id, EventHub())

    def status(self, station_id):
        return {'state': 'stopped'}

    def reload(self, station_id):
        self.reloaded.append(station_id)
        return self.status(station_id)

    def control(self, station_id, action, data=None):
        return {'state': 'paused', 'action': action}

    def restore(self, autostart=()):
        return []

    def stop_all(self):
        pass


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = Path(edge.tools.config.CONFIG_ROOT)
        shutil.copytree(root / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(root / 'pushed' / 'published', self.configs / 'pushed' / 'published')
        self.live = FakeLive()
        self.app = create_edge_app(data=self.tmp / 'data', configs=self.configs, live=self.live)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def events(self, kind):
        return [event for event in self.live.sink.events if event['type'] == kind]

    def test_deploy_changed_is_logged_and_published(self):
        """验证本机切换上线版本：响应带摘要、写 INFO 日志、推 deploy_changed 事件。"""
        with TestClient(self.app) as client:
            with self.assertLogs('edge.tools.api', 'INFO') as logs:
                response = client.put(f'/api/edge/stations/{STATION}/deploy',
                                      json={'recipe': {'id': 'oil-tank', 'version': 6},
                                            'binding': {'id': 'oil-tank-station40-reference', 'version': 4},
                                            'by': '张工'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('已上线', response.json()['message'])
        event = self.events('deploy_changed')[0]
        self.assertEqual((event['by'], event['recipe']['version']), ('张工', 6))
        self.assertTrue(any('张工' in line for line in logs.output))

    def test_workorder_activation_is_logged_and_published(self):
        """验证工单下发：响应摘要含编号，事件带工单号与操作人。"""
        with TestClient(self.app) as client:
            with self.assertLogs('edge.tools.api', 'INFO'):
                response = client.post(f'/api/edge/stations/{STATION}/workorder',
                                       json={'number': 'WO-1', 'product': '油箱A', 'by': '张工'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('WO-1', response.json()['message'])
        event = self.events('workorder_activated')[0]
        self.assertEqual((event['number'], event['by'], event['product']), ('WO-1', '张工', '油箱A'))

    def test_operator_change_is_published(self):
        """验证操作员变更：事件里带上操作员编号，接口回显同样的记录。"""
        with TestClient(self.app) as client:
            response = client.post(f'/api/edge/stations/{STATION}/operator',
                                   json={'id': 'OP-1', 'name': '张工'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('OP-1', response.json()['message'])
        event = self.events('operator_changed')[0]
        self.assertEqual(event['operator']['id'], 'OP-1')

    def test_config_receive_is_published_with_written_versions(self):
        """验证 PC 下发工艺+绑定：事件里写清上线版本与写入了几个版本文件。"""
        recipe = edge.tools.config.load('recipes', 'oil-tank', None, self.configs)
        binding = edge.tools.config.load('bindings', 'oil-tank-station40-reference', None, self.configs)
        changed = {**recipe, 'version': recipe['version'] + 1}
        with TestClient(self.app) as client:
            with self.assertLogs('edge.tools.api', 'INFO'):
                response = client.post(f'/api/edge/stations/{STATION}/config',
                                       json={'recipe': changed, 'binding': binding, 'by': '工艺B'})
        self.assertEqual(response.status_code, 200, response.text)
        event = self.events('config_received')[0]
        self.assertIn(f"v{changed['version']}", event['message'])
        self.assertEqual(event['by'], '工艺B')
        self.assertEqual(sum(1 for item in event['written'] if item['written']), 1)

    def test_control_command_is_published(self):
        """验证控制指令：事件带 action，响应合并运行时状态并附摘要。"""
        with TestClient(self.app) as client:
            response = client.post(f'/api/edge/stations/{STATION}/control', json={'action': 'pause'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['state'], 'paused')
        self.assertIn('pause', response.json()['message'])
        self.assertEqual(self.events('control')[0]['action'], 'pause')

    def test_rejected_request_is_logged_as_warning(self):
        """验证被拒绝的下发也留痕：400 同时写一条 warning，便于排查参数问题。"""
        with TestClient(self.app) as client:
            with self.assertLogs('edge.main', 'WARNING') as logs:
                response = client.post(f'/api/edge/stations/{STATION}/workorder',
                                       json={'number': '', 'by': '张工'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('请填写工单编号', logs.output[0])


if __name__ == '__main__':
    unittest.main()
