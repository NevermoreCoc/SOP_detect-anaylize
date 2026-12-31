"""probe_stream 的收帧统计与 codec 选择规则（不打开任何视频流，也不连相机）。"""
import importlib.util
import unittest
from pathlib import Path

from video import stations

ROOT = Path(__file__).resolve().parents[1]
DETECTION_CONFIGS = ROOT.parent / 'orin_edge' / 'config'


def load(name):
    """按文件名把部署脚本当模块载入（这些脚本不在包的导入路径里）。"""
    spec = importlib.util.spec_from_file_location(f'video_{name}', ROOT / 'deploy' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProbeTest(unittest.TestCase):
    """取流统计与 codec 规则：帧率与首帧延迟按时间戳算，不支持的 codec 进工位校验错误。"""

    def test_summary_and_codec_rule(self):
        module = load('probe_stream')
        self.assertEqual(module.summarize([10.5, 10.6, 10.7, 10.8], 10.0),
                         {'frames': 4, 'fps': 10.0, 'firstFrameS': 0.5})
        self.assertEqual(module.summarize([], 0)['frames'], 0)
        station = stations.load('station40', DETECTION_CONFIGS)
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101',
                             'credentials': 'HIK_S40', 'codec': 'mjpeg'}
        self.assertTrue(any('codec' in e for e in stations.errors(station)))


if __name__ == '__main__':
    unittest.main()
