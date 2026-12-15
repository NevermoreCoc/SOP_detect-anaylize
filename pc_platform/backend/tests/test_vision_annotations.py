import csv
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.utils import HandProcessor

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('collector', ROOT / '1_data_collector.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class VisionAnnotationTests(unittest.TestCase):
    def test_no_hand_returns_explicit_invalid_state(self):
        processor = HandProcessor.__new__(HandProcessor)
        result = SimpleNamespace(multi_hand_landmarks=None, multi_handedness=None)
        self.assertIsNone(processor.extract_features(result))
        metadata = processor.detection_metadata(result)
        self.assertEqual(metadata['valid'], 0)
        self.assertEqual(metadata['left_present'], 0)
        self.assertEqual(metadata['right_present'], 0)

    def test_left_only_keeps_right_padding_and_absolute_wrist(self):
        processor = HandProcessor.__new__(HandProcessor)
        points = [SimpleNamespace(x=.4 + idx * .01, y=.5, z=idx*.001) for idx in range(21)]
        result = SimpleNamespace(
            multi_hand_landmarks=[SimpleNamespace(landmark=points)],
            multi_handedness=[SimpleNamespace(classification=[SimpleNamespace(label='Left')])],
        )
        features = processor.extract_features(result)
        self.assertEqual(len(features), 126)
        self.assertTrue(np.allclose(features[:3], [0, 0, 0]))
        self.assertEqual(features[63:], [0] * 63)
        metadata = processor.detection_metadata(result)
        self.assertEqual(metadata['left_wrist_x'], .4)
        self.assertEqual(metadata['left_present'], 1)
        self.assertEqual(metadata['right_present'], 0)

    def test_saved_annotation_preserves_original_time_and_no_hand_state(self):
        with tempfile.TemporaryDirectory() as directory:
            annotator = collector.VideoAnnotator.__new__(collector.VideoAnnotator)
            annotator.video_path = str(ROOT / 'test_video.mp4')
            annotator.output_csv_path = Path(directory) / 'annotation_test.csv'
            annotator.current_frame_idx = 120
            annotator.fps = 60
            annotator.current_label = 2
            annotator.annotations = {}
            processor = HandProcessor.__new__(HandProcessor)
            metadata = processor.detection_metadata(SimpleNamespace(multi_hand_landmarks=None, multi_handedness=None))
            annotator.record(None, metadata)
            annotator.save_data()
            with annotator.output_csv_path.open(newline='', encoding='utf-8-sig') as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row['source_video'], annotator.video_path)
            self.assertEqual(row['timestamp_s'], '2.0')
            self.assertEqual(row['frame_idx'], '120')
            self.assertEqual(row['valid'], '0')
            self.assertEqual(row['label'], '2')


if __name__ == '__main__':
    unittest.main()
