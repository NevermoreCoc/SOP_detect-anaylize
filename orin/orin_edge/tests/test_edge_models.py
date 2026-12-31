"""模型下发：只接收与工位绑定指纹一致的 .pt，在本机转换（测试里用假转换器），失败保留旧 engine。

权重内容是合成的假字节，转换器也是假的，所以这里验证的是校验、回执与切换流程，不是 TensorRT 导出结果。
依赖 config/pushed/published 下已发布绑定与工位配置，测试用临时副本。
边界：不碰真实模型文件与真实推理，只覆盖下发到落盘这一段。
"""
import base64
import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import edge.tools.config
from edge.station import models, stations
from edge.records.cycles import CycleStore
STATION = 'station40'
VERSION = 9


def fake_exporter(entry, root=None, half=True):
    """假的转换器：只写一个占位 engine 文件，避免测试里真的跑 TensorRT。"""
    target = Path(entry['engine'])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b'engine ' + entry['model'].encode())
    return {**entry, 'half': half, 'engineSha256': '0' * 64}


class ModelDispatchTest(unittest.TestCase):
    """模型下发的校验、转换回执与 engine 切换；权重与 engine 都是合成内容。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        root = Path(edge.tools.config.CONFIG_ROOT)
        shutil.copytree(root / 'pushed' / 'stations', self.configs / 'pushed' / 'stations')
        shutil.copytree(root / 'pushed' / 'published', self.configs / 'pushed' / 'published')
        self.store = CycleStore(self.tmp / 'data' / 'stations')
        self.root = self.tmp / 'repo'
        self.payload = b'fake weights of the dispatched model'
        self.sha = hashlib.sha256(self.payload).hexdigest()
        station = stations.load(STATION, self.configs)
        deploy = station['deploy']
        binding = copy.deepcopy(edge.tools.config.load('bindings', deploy['binding']['id'], deploy['binding']['version'],
                                                self.configs))
        binding['version'] = VERSION
        binding['models']['parts']['sha256'] = self.sha
        path = edge.tools.config.path_of('bindings', binding['id'], VERSION, self.configs)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((json.dumps(binding, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        stations.save({**station, 'deploy': {'recipe': deploy['recipe'],
                                             'binding': {'id': binding['id'], 'version': VERSION}}}, self.configs)
        self.out = self.root / 'models' / 'engines' / f"{binding['id']}-v{VERSION}"
        self.engine = self.out / 'parts.engine'
        self.others = ('wrenchHeads', 'penKeypoints')
        # 之前已经导出的两个模型，让这次下发能把工位的引擎集合补全
        self.out.mkdir(parents=True)
        for model in self.others:
            (self.out / f'{model}.engine').write_bytes(b'old engine')
        (self.out / 'manifest.json').write_bytes((json.dumps(
            {'binding': {'id': binding['id'], 'version': VERSION},
             'models': [{'model': m, 'sha256': binding['models'][m]['sha256']} for m in self.others]},
            ensure_ascii=False) + '\n').encode('utf-8'))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def data(self, sha=None, filename='parts.pt', payload=None, **extra):
        """拼一条下发请求体；默认用 setUp 里生成的合成权重与其 sha256。"""
        body = payload if payload is not None else self.payload
        return {'sha256': sha or self.sha, 'filename': filename, 'contentBase64': base64.b64encode(body).decode(),
                'by': '张工', **extra}

    def test_dispatch_converts_and_switches_engines(self):
        """验证下发成功后 engine 落盘、manifest 补齐三个模型、工位 runtime 切到新 engine，并记一条 model 类型 deployment。"""
        job = models.receive(self.store, STATION, self.data(), self.configs, root=self.root, exporter=fake_exporter,
                             wait=True)
        self.assertEqual(job['state'], 'done', job.get('error'))
        self.assertEqual(job['models'], ['parts'])
        self.assertTrue(self.engine.exists())
        manifest = json.loads((self.engine.parent / 'manifest.json').read_text(encoding='utf-8'))
        models_done = {m['model']: m for m in manifest['models']}
        self.assertEqual(sorted(models_done), ['parts', 'penKeypoints', 'wrenchHeads'])
        self.assertEqual((manifest['binding']['version'], models_done['parts']['sha256']), (VERSION, self.sha))
        station = stations.load(STATION, self.configs)
        self.assertEqual(station['runtime']['engines']['parts'],
                         f'models/engines/{manifest["binding"]["id"]}-v{VERSION}/parts.engine')
        self.assertEqual(self.store.deployments(STATION)[-1]['kind'], 'model')
        self.assertEqual(models.current(self.store, STATION)['state'], 'done')
        self.assertTrue(models.history(self.store, STATION))

    def test_failed_conversion_keeps_the_old_engine(self):
        """验证转换失败时任务记 failed、旧 engine 与 manifest 原样保留，工位 runtime 不变。"""
        self.engine.write_bytes(b'old engine')
        before = stations.load(STATION, self.configs)['runtime']['engines']

        def broken(entry, root=None, half=True):
            raise ValueError('TensorRT 导出失败')

        job = models.receive(self.store, STATION, self.data(), self.configs, root=self.root, exporter=broken, wait=True)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('TensorRT 导出失败', job['error'])
        self.assertEqual(self.engine.read_bytes(), b'old engine')
        manifest = json.loads((self.out / 'manifest.json').read_text(encoding='utf-8'))
        self.assertNotIn('parts', [m['model'] for m in manifest['models']])
        self.assertEqual(stations.load(STATION, self.configs)['runtime']['engines'], before)

    def test_partial_dispatch_waits_for_the_remaining_models(self):
        """验证只转出部分模型时任务状态为 partial 并列出缺失模型，且不切换工位 runtime。"""
        (self.out / 'manifest.json').unlink()
        for model in self.others:
            (self.out / f'{model}.engine').unlink()
        before = stations.load(STATION, self.configs)['runtime']['engines']
        job = models.receive(self.store, STATION, self.data(), self.configs, root=self.root, exporter=fake_exporter,
                             wait=True)
        self.assertEqual(job['state'], 'partial')
        self.assertEqual(job['missing'], sorted(self.others))
        self.assertTrue(self.engine.exists())
        self.assertEqual(stations.load(STATION, self.configs)['runtime']['engines'], before)

    def test_receive_rejects_bad_input(self):
        """验证缺操作人、sha 不匹配、非 .pt 文件名、坏 base64 与未登记权重都被拒，且未登记的权重不落盘。"""
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, {**self.data(), 'by': ''}, self.configs, root=self.root)
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, self.data(sha='abc'), self.configs, root=self.root)
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, self.data(filename='parts.onnx'), self.configs, root=self.root)
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, {**self.data(), 'contentBase64': '***'}, self.configs,
                           root=self.root)
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, self.data(payload=b'other weights'), self.configs, root=self.root)
        other = hashlib.sha256(b'unregistered weights').hexdigest()
        with self.assertRaises(ValueError):
            models.receive(self.store, STATION, self.data(sha=other, payload=b'unregistered weights'), self.configs,
                           root=self.root)
        self.assertFalse((self.root / 'models' / 'pt' / 'dispatch' / other).exists())

    def test_route_reports_conversions(self):
        """验证查询接口初始状态为 idle，非法请求与缺字段的下发都返回 400。"""
        from fastapi.testclient import TestClient
        from edge.main import create_edge_app
        with TestClient(create_edge_app(data=self.tmp / 'api', configs=self.configs)) as client:
            base = f'/api/edge/stations/{STATION}'
            self.assertEqual(client.get(f'{base}/models/conversion').json()['conversion']['state'], 'idle')
            bad = client.post(f'{base}/models', json={'sha256': 'abc', 'filename': 'a.pt', 'contentBase64': ''})
            self.assertEqual(bad.status_code, 400)
            missing = client.post(f'{base}/models', json={**self.data(), 'by': ''})
            self.assertEqual(missing.status_code, 400)


if __name__ == '__main__':
    unittest.main()
