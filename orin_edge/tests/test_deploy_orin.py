"""部署与工具脚本里不需要 Jetson 就能测的部分：版本解析、导出规划与取流统计。

check_env／probe_stream 在 deploy/orin，export_engines 在 edge/tools，均按文件路径动态载入，
只调用它们的纯函数；不装环境、不连相机、不跑 TensorRT，输入都是合成文本与数值。
边界：真机上的 JetPack、GStreamer 与 engine 导出结果不在这里验证。
"""
import importlib.util
import unittest
from pathlib import Path

import edge.tools.config
from edge.station import stations
DEPLOY = Path(__file__).resolve().parents[1] / 'deploy' / 'orin'
TOOLS = Path(__file__).resolve().parents[1] / 'edge' / 'tools'


def load(name, folder=DEPLOY):
    """按文件名把脚本当模块载入（这些脚本不在包的导入路径里）。"""
    spec = importlib.util.spec_from_file_location(f'deploy_{name}', folder / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckEnvTest(unittest.TestCase):
    """check_env 的解析与探测包装：L4T 版本映射、GStreamer 标记、探测异常的处理。"""

    def setUp(self):
        self.m = load('check_env')

    def test_tegra_release_maps_to_jetpack_line(self):
        """验证 R36／R35 分别映射到 JetPack 6.x／5.1.x，无法解析的文本返回 (None, None)。"""
        text = '# R36 (release), REVISION: 3.0, GCID: 36191598, BOARD: generic, EABI: aarch64, DATE: Mon May 6 2024'
        self.assertEqual(self.m.parse_tegra_release(text), ('36.3.0', '6.x'))
        self.assertEqual(self.m.parse_tegra_release('# R35 (release), REVISION: 4.1, GCID: 1')[1], '5.1.x')
        self.assertEqual(self.m.parse_tegra_release('garbage'), (None, None))

    def test_gstreamer_flag_and_failed_probe(self):
        """验证构建信息带 YES 判为有 GStreamer、为 NO 判为没有；探测抛异常时记为失败并保留异常名。"""
        self.assertTrue(self.m.gstreamer_in_opencv('  Video I/O:\n    GStreamer:                   YES (1.20.3)\n'))
        self.assertFalse(self.m.gstreamer_in_opencv('    GStreamer:                   NO\n'))
        result = self.m.check('x', True, lambda: 1 / 0)
        self.assertFalse(result['ok'])
        self.assertIn('ZeroDivisionError', result['detail'])


class ExportPlanTest(unittest.TestCase):
    """export_engines 的导出规划与 runtime 字段（不真的导出 engine）。"""

    def test_plan_covers_yolo_models_and_station_block(self):
        """验证规划只列 YOLO 模型、任务类型取自 TASKS，拼出的 runtime 字段能通过工位校验。"""
        m = load('export_engines', TOOLS)
        binding = edge.tools.config.load('bindings', 'oil-tank-station40-reference')
        out = m.ROOT / 'models' / 'engines' / 'b-v3'
        entries = m.plan(binding, out)
        self.assertEqual({e['model'] for e in entries}, {'parts', 'wrenchHeads', 'penKeypoints'})
        self.assertEqual(next(e for e in entries if e['model'] == 'penKeypoints')['task'], 'pose')
        block = m.runtime_block(entries)
        self.assertEqual(block['device'], 'cuda:0')
        self.assertEqual(block['engines']['parts'], 'models/engines/b-v3/parts.engine')
        station = stations.load('station40')
        station['runtime'] = {**station['runtime'], **block}
        self.assertEqual(stations.errors(station), [])


class ProbeTest(unittest.TestCase):
    """probe_stream 的收帧统计与 codec 选择规则（不打开任何视频流）。"""

    def test_summary_and_codec_rule(self):
        """验证帧率与首帧延迟按合成时间戳算出，空输入给 0；不支持的 codec 会进工位校验错误。"""
        m = load('probe_stream')
        self.assertEqual(m.summarize([10.5, 10.6, 10.7, 10.8], 10.0), {'frames': 4, 'fps': 10.0, 'firstFrameS': 0.5})
        self.assertEqual(m.summarize([], 0)['frames'], 0)
        station = stations.load('station40')
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101',
                             'credentials': 'HIK_S40', 'codec': 'mjpeg'}
        self.assertTrue(any('codec' in e for e in stations.errors(station)))


if __name__ == '__main__':
    unittest.main()
