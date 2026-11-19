"""Edge deployment helpers that run without a Jetson: version parsing, export planning, stream summaries."""
import importlib.util
import unittest
from pathlib import Path

import sop_configs
from prototype_sop.board import stations

DEPLOY = Path(__file__).resolve().parents[1] / 'deploy' / 'orin'


def load(name):
    spec = importlib.util.spec_from_file_location(f'deploy_{name}', DEPLOY / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckEnvTest(unittest.TestCase):
    def setUp(self):
        self.m = load('check_env')

    def test_tegra_release_maps_to_jetpack_line(self):
        text = '# R36 (release), REVISION: 3.0, GCID: 36191598, BOARD: generic, EABI: aarch64, DATE: Mon May 6 2024'
        self.assertEqual(self.m.parse_tegra_release(text), ('36.3.0', '6.x'))
        self.assertEqual(self.m.parse_tegra_release('# R35 (release), REVISION: 4.1, GCID: 1')[1], '5.1.x')
        self.assertEqual(self.m.parse_tegra_release('garbage'), (None, None))

    def test_gstreamer_flag_and_failed_probe(self):
        self.assertTrue(self.m.gstreamer_in_opencv('  Video I/O:\n    GStreamer:                   YES (1.20.3)\n'))
        self.assertFalse(self.m.gstreamer_in_opencv('    GStreamer:                   NO\n'))
        result = self.m.check('x', True, lambda: 1 / 0)
        self.assertFalse(result['ok'])
        self.assertIn('ZeroDivisionError', result['detail'])


class ExportPlanTest(unittest.TestCase):
    def test_plan_covers_yolo_models_and_station_block(self):
        m = load('export_engines')
        binding = sop_configs.load('bindings', 'oil-tank-station40-reference', 3)
        out = m.ROOT / 'outputs' / 'engines' / 'b-v3'
        entries = m.plan(binding, out)
        self.assertEqual({e['model'] for e in entries}, {'parts', 'wrenchHeads', 'penKeypoints'})
        self.assertEqual(next(e for e in entries if e['model'] == 'penKeypoints')['task'], 'pose')
        block = m.runtime_block(entries)
        self.assertEqual(block['device'], 'cuda:0')
        self.assertEqual(block['engines']['parts'], 'outputs/engines/b-v3/parts.engine')
        station = stations.load('station40')
        station['runtime'] = {**station['runtime'], **block}
        self.assertEqual(stations.errors(station), [])


class ProbeTest(unittest.TestCase):
    def test_summary_and_codec_rule(self):
        m = load('probe_stream')
        self.assertEqual(m.summarize([10.5, 10.6, 10.7, 10.8], 10.0), {'frames': 4, 'fps': 10.0, 'firstFrameS': 0.5})
        self.assertEqual(m.summarize([], 0)['frames'], 0)
        station = stations.load('station40')
        station['source'] = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@10.0.0.2/Streaming/Channels/101',
                             'credentials': 'HIK_S40', 'codec': 'mjpeg'}
        self.assertTrue(any('codec' in e for e in stations.errors(station)))


if __name__ == '__main__':
    unittest.main()
