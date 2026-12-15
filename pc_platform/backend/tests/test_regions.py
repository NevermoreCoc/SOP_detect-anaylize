import copy
import json
import tempfile
import unittest
from pathlib import Path

from app.project_config import FEATURE_VERSION
from app.video.regions import (load_regions, model_feature_version, point_in_polygon, region_feature_names,
                     region_features, regions_containing, validate_regions)

ROOT = Path(__file__).resolve().parents[1]
SQUARE = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]]
# L shape: the notch (0.5-0.9, 0.5-0.9) is outside.
L_SHAPE = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.5], [0.5, 0.5], [0.5, 0.9], [0.1, 0.9]]


def config(regions):
    return {'confirmed': True, 'regions': regions}


class RegionTests(unittest.TestCase):
    def test_point_in_convex_and_concave_polygon(self):
        self.assertTrue(point_in_polygon(0.2, 0.2, SQUARE))
        self.assertFalse(point_in_polygon(0.4, 0.2, SQUARE))
        self.assertTrue(point_in_polygon(0.3, 0.7, L_SHAPE))
        self.assertFalse(point_in_polygon(0.7, 0.7, L_SHAPE))

    def test_overlapping_regions_both_reported(self):
        regions = [{'id': 'a', 'polygon': SQUARE}, {'id': 'b', 'polygon': L_SHAPE}]
        self.assertEqual(regions_containing(0.2, 0.2, regions), frozenset({'a', 'b'}))
        self.assertEqual(regions_containing(0.95, 0.95, regions), frozenset())

    def test_validation(self):
        good = {'id': 'bin', 'polygon': SQUARE}
        validate_regions(config([good]))
        with self.assertRaisesRegex(ValueError, '尚未确认'):
            validate_regions({'confirmed': False, 'regions': [good]})
        validate_regions({'confirmed': False, 'regions': [good]}, require_confirmed=False)
        bad_cases = [
            [good, good],                                          # duplicate id
            [{'id': '料盒', 'polygon': SQUARE}],                    # id must be ASCII (drawn by OpenCV)
            [{'id': 'bin', 'polygon': SQUARE[:2]}],                # fewer than 3 points
            [{'id': 'bin', 'polygon': [[0, 0], [1.5, 0], [1, 1]]}],  # outside 0-1
            [{'id': 'bin', 'polygon': [[0, 0], [0.5, 0.5], [1, 1]]}],  # zero area
        ]
        for regions in bad_cases:
            with self.assertRaises(ValueError, msg=regions):
                validate_regions(config(regions))

    def test_pending_station_config_is_not_usable_yet(self):
        with self.assertRaisesRegex(ValueError, '尚未确认'):
            load_regions(ROOT / 'config/regions.json')
        self.assertEqual(load_regions(ROOT / 'config/regions.json', require_confirmed=False)['regions'], [])

    def test_region_features_layout(self):
        regions = [{'id': 'a', 'polygon': SQUARE}, {'id': 'b', 'polygon': L_SHAPE}]
        names = region_feature_names(regions)
        self.assertEqual(names[:5], ['left_present', 'left_wrist_x', 'left_wrist_y', 'left_in_a', 'left_in_b'])
        row = {'left_present': 0, 'left_wrist_x': '', 'left_wrist_y': '',
               'right_present': 1, 'right_wrist_x': 0.2, 'right_wrist_y': 0.2}
        values = region_features(row, regions)
        self.assertEqual(len(values), len(names))
        self.assertEqual(values[:5], [0.0] * 5)        # missing hand -> zeros, present flag 0
        self.assertEqual(values[5:], [1.0, 0.2, 0.2, 1.0, 1.0])

    def test_feature_version_changes_with_regions(self):
        self.assertEqual(model_feature_version([]), FEATURE_VERSION)
        self.assertNotEqual(model_feature_version([{'id': 'a', 'polygon': SQUARE}]), FEATURE_VERSION)

    def test_demo_regions_marked_synthetic(self):
        demo = load_regions(ROOT / 'examples/demo_regions.json')
        self.assertIn('合成示例', demo['note'])


class ROIPreviewTests(unittest.TestCase):
    def test_preview_draws_region_on_frame(self):
        import cv2
        import numpy as np
        import app.video.roi_preview as roi_preview
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            writer = cv2.VideoWriter(str(path / 'v.avi'), cv2.VideoWriter_fourcc(*'MJPG'), 30, (200, 100))
            for _ in range(30):
                writer.write(np.zeros((100, 200, 3), dtype=np.uint8))
            writer.release()
            regions_path = path / 'regions.json'
            regions_path.write_text(json.dumps({'confirmed': False, 'regions': [{'id': 'bin', 'polygon': SQUARE}]}),
                                    encoding='utf-8')
            output = path / '预览.png'  # non-ASCII path must work on Windows
            roi_preview.run(SimpleNamespace(video=path / 'v.avi', time=0.5, regions=regions_path,
                                            output=output, grid=False, hands=False))
            image = cv2.imdecode(np.fromfile(str(output), dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(image.shape, (100, 200, 3))
            self.assertGreater(int(image[20, 50].sum()), 0)    # inside region: tinted
            self.assertEqual(int(image[90, 190].sum()), 0)     # far outside: untouched

    def test_time_outside_video_rejected(self):
        import app.video.roi_preview as roi_preview
        with self.assertRaises(ValueError):
            roi_preview.read_frame(ROOT / 'missing.avi', 0)


if __name__ == '__main__':
    unittest.main()
