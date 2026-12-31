"""推理后端选择与权重定位（edge.recognition.inference、edge.facts.extract.resolve_weights）。

输入是合成的工位 runtime 配置与临时目录里的合成权重文件，不加载真实模型、不调用视觉库。
"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from edge.facts.extract import resolve_weights
from edge.recognition.inference import resolve_runtime


class ResolveRuntimeTests(unittest.TestCase):
    """Jetson 用配置的 engine；非 Jetson 按 CUDA 可用性选 cpu / cuda，cuda 时本机 engine 照用。"""

    def test_jetson_keeps_device_and_engines(self):
        settings = {'device': 'cuda:0', 'engines': {'parts': 'models/engines/a/parts.engine'}}
        self.assertEqual(resolve_runtime(settings, jetson=True, cuda=False),
                         {'device': 'cuda:0', 'engines': {'parts': 'models/engines/a/parts.engine'},
                          'accelerator': 'NPU'})

    def test_non_jetson_drops_engines_and_falls_back_to_cpu_without_cuda(self):
        settings = {'device': 'cuda:0', 'engines': {'parts': 'models/engines/a/parts.engine'}}
        self.assertEqual(resolve_runtime(settings, jetson=False, cuda=False),
                         {'device': 'cpu', 'engines': {}, 'accelerator': 'CPU'})

    def test_non_jetson_keeps_local_engines_when_cuda_available(self):
        settings = {'device': 'cuda:1', 'engines': {'parts': 'models/engines/a/parts.engine'}}
        self.assertEqual(resolve_runtime(settings, jetson=False, cuda=True),
                         {'device': 'cuda:1', 'engines': {'parts': 'models/engines/a/parts.engine'},
                          'accelerator': 'GPU'})

    def test_non_jetson_gpu_without_engines_uses_pt(self):
        settings = {'device': 'cuda:1', 'engines': {}}
        self.assertEqual(resolve_runtime(settings, jetson=False, cuda=True),
                         {'device': 'cuda:1', 'engines': {}, 'accelerator': 'GPU'})

    def test_explicit_cpu_stays_cpu(self):
        settings = {'device': 'cpu', 'engines': {}}
        self.assertEqual(resolve_runtime(settings, jetson=False, cuda=True),
                         {'device': 'cpu', 'engines': {}, 'accelerator': 'CPU'})


class ResolveWeightsTests(unittest.TestCase):
    """权重优先登记路径；缺失或指纹不符时按 sha256 在 models/pt 下找。"""

    def test_uses_registered_path_when_fingerprint_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'models/pt/demo/last.pt'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'weights')
            spec = {'weights': 'models/pt/demo/last.pt', 'sha256': hashlib.sha256(b'weights').hexdigest()}
            self.assertEqual(resolve_weights('demo', spec, root), path)

    def test_finds_weights_by_sha256_when_registered_path_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'models/pt/demo/last.pt'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'weights')
            spec = {'weights': 'outputs/demo/last.pt', 'sha256': hashlib.sha256(b'weights').hexdigest()}
            self.assertEqual(resolve_weights('demo', spec, root), path)

    def test_rejects_mismatched_or_missing_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'models/pt/demo/last.pt'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'other')
            spec = {'weights': 'models/pt/demo/last.pt', 'sha256': hashlib.sha256(b'weights').hexdigest()}
            with self.assertRaisesRegex(ValueError, '指纹不一致'):
                resolve_weights('demo', spec, root)
            spec = {'weights': 'models/pt/missing/last.pt', 'sha256': hashlib.sha256(b'weights').hexdigest()}
            with self.assertRaisesRegex(ValueError, '权重不存在'):
                resolve_weights('demo', spec, root)


if __name__ == '__main__':
    unittest.main()
