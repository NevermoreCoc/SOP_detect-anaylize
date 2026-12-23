"""工单与操作员：本地已发布版本才能切换、断网沿用本地版本、接口回执。

版本切换只改工位配置的上线指针和 deployment 记录，不动已发布的工艺与绑定文件；
这些测试用 sandbox 里的配置副本，工单／操作员内容是合成输入，避免碰到仓库里的工位配置。
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import edge.tools.config
from edge.station import stations, workorders
from edge.records.cycles import CycleStore
STATION = 'station40'


class WorkorderTest(unittest.TestCase):
    """工单激活、替换、历史与操作员持久化；配置目录是仓库配置的临时副本，工单内容是合成的测试数据。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = Path(edge.tools.config.CONFIG_ROOT)
        shutil.copytree(root / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(root / 'pushed' / 'published', self.configs / 'pushed' / 'published')
        self.store = CycleStore(self.tmp / 'stations')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_activation_keeps_local_versions_and_is_recorded(self):
        """验证不带版本激活时沿用当前上线版本，只写本地工单记录，不改工位配置、不写 deployment。"""
        before = stations.load(STATION, self.configs)['deploy']
        record = workorders.activate(self.store, STATION, {'number': 'WO-1', 'product': '油箱A', 'by': '张工'},
                                     self.configs)
        self.assertEqual(record['number'], 'WO-1')
        self.assertEqual((record['recipe'], record['binding']), (before['recipe'], before['binding']))
        self.assertEqual(workorders.current(self.store, STATION)['number'], 'WO-1')
        self.assertEqual([r['number'] for r in workorders.history(self.store, STATION)], ['WO-1'])
        self.assertEqual(stations.load(STATION, self.configs)['deploy'], before)
        self.assertEqual(self.store.deployments(STATION), [])

    def test_activation_switches_to_published_versions(self):
        """验证指定已发布的工艺与绑定版本后，工位上线指针跟着切换，并记一条 workorder 类型的 deployment。"""
        record = workorders.activate(self.store, STATION,
                                     {'number': 'WO-2', 'by': '张工', 'recipe': {'id': 'oil-tank', 'version': 6},
                                      'binding': {'id': 'oil-tank-station40-reference', 'version': 4}}, self.configs)
        station = stations.load(STATION, self.configs)
        self.assertEqual(station['deploy'], {'recipe': {'id': 'oil-tank', 'version': 6},
                                             'binding': {'id': 'oil-tank-station40-reference', 'version': 4}})
        self.assertEqual((record['recipe']['version'], record['binding']['version']), (6, 4))
        self.assertEqual(self.store.deployments(STATION)[-1]['kind'], 'workorder')
        self.assertEqual(stations.errors(station, self.configs), [])

    def test_activation_rejects_unpublished_or_incomplete_versions(self):
        """验证未发布版本、只给配方不给绑定、缺单号、缺操作人的工单都被拒，且不会留下当前工单。"""
        with self.assertRaises(ValueError):
            workorders.activate(self.store, STATION, {'number': 'WO-3', 'by': '张工',
                                                      'recipe': {'id': 'oil-tank', 'version': 99},
                                                      'binding': {'id': 'oil-tank-station40-reference', 'version': 4}},
                                self.configs)
        with self.assertRaises(ValueError):
            workorders.activate(self.store, STATION, {'number': 'WO-3', 'by': '张工',
                                                      'recipe': {'id': 'oil-tank', 'version': 6}}, self.configs)
        with self.assertRaises(ValueError):
            workorders.activate(self.store, STATION, {'number': 'WO-3'}, self.configs)
        with self.assertRaises(ValueError):
            workorders.activate(self.store, STATION, {'by': '张工'}, self.configs)
        self.assertIsNone(workorders.current(self.store, STATION))

    def test_later_activation_replaces_the_current_one(self):
        """验证后一单激活后当前工单被替换，历史仍按顺序保留两单。"""
        workorders.activate(self.store, STATION, {'number': 'WO-4', 'by': '张工'}, self.configs)
        workorders.activate(self.store, STATION, {'number': 'WO-5', 'by': '李工'}, self.configs)
        self.assertEqual(workorders.current(self.store, STATION)['number'], 'WO-5')
        self.assertEqual([r['number'] for r in workorders.history(self.store, STATION)], ['WO-4', 'WO-5'])

    def test_operator_is_persisted(self):
        """验证操作员可写入并读回；只给姓名不给编号时抛 ValueError。"""
        self.assertIsNone(workorders.operator(self.store, STATION))
        record = workorders.set_operator(self.store, STATION, {'id': 'OP-7', 'name': '李工'}, self.configs)
        self.assertEqual((record['id'], record['name']), ('OP-7', '李工'))
        self.assertEqual(workorders.operator(self.store, STATION)['id'], 'OP-7')
        with self.assertRaises(ValueError):
            workorders.set_operator(self.store, STATION, {'name': '没有编号'}, self.configs)


class WorkorderRouteTest(unittest.TestCase):
    """HTTP 接口层：工单与操作员的读写回执，以及非法控制指令的返回码。配置用临时副本，单据是合成数据。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = Path(edge.tools.config.CONFIG_ROOT)
        shutil.copytree(root / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(root / 'pushed' / 'published', self.configs / 'pushed' / 'published')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_routes_report_and_apply_workorders(self):
        """验证工单与操作员接口的读写回执，以及缺字段的控制指令返回 400。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with TestClient(create_edge_app(data=self.tmp / 'data', configs=self.configs)) as client:
            base = f'/api/edge/stations/{STATION}'
            blank = client.get(f'{base}/workorder').json()
            self.assertEqual((blank['current'], blank['history']), (None, []))
            self.assertEqual(client.post(f'{base}/workorder', json={'number': 'WO-9'}).status_code, 400)
            created = client.post(f'{base}/workorder', json={'number': 'WO-9', 'by': '张工'})
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()['workorder']['number'], 'WO-9')
            self.assertEqual(created.json()['station']['live']['workorder']['number'], 'WO-9')
            listed = client.get('/api/edge/workorders').json()['workorders']
            self.assertEqual([row['current']['number'] for row in listed if row['current']], ['WO-9'])
            signed = client.post(f'{base}/operator', json={'id': 'OP-1'})
            self.assertEqual(signed.json()['operator']['id'], 'OP-1')
            self.assertEqual(client.get(f'{base}/operator').json()['operator']['id'], 'OP-1')
            self.assertEqual(client.post(f'{base}/control', json={}).status_code, 400)
            self.assertEqual(client.post(f'{base}/control', json={'action': 'pause'}).status_code, 400)

    def test_record_carries_workorder_and_operator(self):
        """验证工单与操作员落盘到工位目录下的 workorder.json 与 workorders.jsonl。"""
        store = CycleStore(self.tmp / 'data')
        workorders.activate(store, STATION, {'number': 'WO-11', 'by': '张工'}, self.configs)
        workorders.set_operator(store, STATION, {'id': 'OP-2'}, self.configs)
        self.assertEqual(workorders.current(store, STATION)['number'], 'WO-11')
        self.assertEqual(json.loads((store.station_dir(STATION) / 'workorder.json').read_text(encoding='utf-8'))
                         ['number'], 'WO-11')
        self.assertTrue((store.station_dir(STATION) / 'workorders.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
