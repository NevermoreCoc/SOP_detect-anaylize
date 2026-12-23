"""基准脚本的纯逻辑单测：统计、版本解析、engine 路径回退与结果落盘。

不加载 ultralytics、不碰真实模型与相机——性能数字本身由 tests/bench_pt_vs_engine.py 手动跑。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench_pt_vs_engine as bench


class SummarizeTest(unittest.TestCase):
    """耗时统计口径：毫秒均值/中位/P95 与 FPS。"""

    def test_stats_in_milliseconds(self):
        stats = bench.summarize([0.01, 0.02, 0.03, 0.04])
        self.assertEqual(stats['runs'], 4)
        self.assertAlmostEqual(stats['meanMs'], 25.0)
        self.assertAlmostEqual(stats['p50Ms'], 25.0)
        self.assertAlmostEqual(stats['p95Ms'], 38.5)
        self.assertAlmostEqual(stats['minMs'], 10.0)
        self.assertAlmostEqual(stats['fps'], 40.0)

    def test_empty_samples(self):
        self.assertEqual(bench.summarize([]), {})


class BindingTest(unittest.TestCase):
    """绑定版本取最大号，而不是按字符串排序（v10 要大于 v2）。"""

    def test_latest_version_is_numeric(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'config' / 'published' / 'bindings' / 'demo'
            folder.mkdir(parents=True)
            for version in (2, 10):
                (folder / f'v{version}.json').write_text('{}', encoding='utf-8')
            self.assertEqual(bench.latest_version('demo', root=tmp), 10)

    def test_missing_binding_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                bench.latest_version('nope', root=tmp)


class EnginePathTest(unittest.TestCase):
    """换机器后清单里的绝对路径失效时，回退到 engine 目录下的同名文件。"""

    def test_falls_back_to_sibling_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'models' / 'engines' / 'demo-v4'
            folder.mkdir(parents=True)
            (folder / 'parts.engine').write_bytes(b'engine')
            manifest = {'binding': {'id': 'demo', 'version': 4},
                        'models': [{'model': 'parts', 'engine': '/nonexistent/parts.engine'}]}
            found = bench.engine_paths(manifest, root=root)
            self.assertEqual(found['parts'], folder / 'parts.engine')


class ReportTest(unittest.TestCase):
    """结果落盘：JSON 可复核、Markdown 可读，且使用 LF 行尾。"""

    def report(self):
        return {'generatedAt': '2026-12-15T10:00:00+08:00', 'binding': 'demo', 'bindingVersion': 4,
                'input': 'synthetic', 'note': '测试口径', 'warmup': 1, 'runs': 2, 'device': 'cuda:0',
                'results': [{'model': 'parts', 'kind': 'detector', 'imgsz': 640, 'speedup': 4.2,
                             'pt': {'meanMs': 42.0, 'p95Ms': 45.0, 'fps': 23.8, 'runs': 2, 'readyS': 0.5},
                             'engine': {'meanMs': 10.0, 'p95Ms': 11.0, 'fps': 100.0, 'runs': 2, 'readyS': 0.3}}]}

    def test_writes_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            json_path, markdown_path = bench.save_report(self.report(), tmp)
            self.assertTrue(json_path.exists() and markdown_path.exists())
            saved = json.loads(json_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['results'][0]['speedup'], 4.2)
            text = markdown_path.read_text(encoding='utf-8')
            self.assertIn('parts', text)
            self.assertIn('4.2', text)
            self.assertIn('就绪耗时', text)
            self.assertNotIn('\r\n', markdown_path.read_bytes().decode('utf-8'))

    def test_error_row_renders_without_crash(self):
        report = self.report()
        report['results'][0]['engine'] = {'error': '文件不存在：/tmp/x.engine'}
        markdown = bench.render_markdown(report)
        self.assertIn('文件不存在', markdown)


if __name__ == '__main__':
    unittest.main()
