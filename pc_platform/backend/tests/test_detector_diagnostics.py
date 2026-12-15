import json
import csv
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from app.dataset.compare_detector_trials import scoped_counts, validate_diagnostics, error_breakdown, shared_diagnostics
from app.dataset.detect_object_review import load_frames
from app.dataset.expand_detector_samples import objects_for_crop
from app.training.train_detector_trial import sha256


class DetectorDiagnosticsTests(unittest.TestCase):
    def test_new_categories_are_excluded_from_shared_model_comparison(self):
        diagnostic = {'classes': [{'id':0,'name':'tank'}, {'id':1,'name':'paint_pen'}],
                      'images':[{'class_scope':[0,1], 'objects':[{'class_id':0},{'class_id':1}]}]}
        result = shared_diagnostics(diagnostic, {0:'tank'})
        self.assertEqual(result['images'][0]['class_scope'], [0])
        self.assertEqual(result['images'][0]['objects'], [{'class_id':0}])
        self.assertEqual(diagnostic['images'][0]['class_scope'], [0,1])
        with self.assertRaisesRegex(ValueError, '重排'):
            shared_diagnostics(diagnostic, {0:'paint_pen'})

    def test_localization_deviation_is_not_promoted_to_correct_detection(self):
        truth=[{'class_id':0,'bbox_xyxy':[0,0,10,10]}]
        predictions=[{'class_id':0,'bbox_xyxy':[0,0,30,10],'confidence':.9}]
        errors=error_breakdown(truth,predictions,[0])['counts']
        self.assertEqual(errors['matched'],0)
        self.assertEqual(errors['localization_deviation'],1)
        self.assertEqual(errors['missing_without_near_prediction'],0)

    def test_wrong_class_at_same_position_is_distinguished_from_absence(self):
        truth=[{'class_id':0,'bbox_xyxy':[0,0,10,10]}]
        predictions=[{'class_id':1,'bbox_xyxy':[0,0,10,10],'confidence':.9}]
        errors=error_breakdown(truth,predictions,[0,1])['counts']
        self.assertEqual(errors['matched'],0)
        self.assertEqual(errors['class_mismatch'],1)

    def test_duplicate_box_is_not_used_to_explain_a_missing_reference(self):
        truth=[{'class_id':0,'bbox_xyxy':[0,0,10,10]}, {'class_id':0,'bbox_xyxy':[30,30,40,40]}]
        predictions=[{'class_id':0,'bbox_xyxy':[0,0,10,10],'confidence':score} for score in (.9,.8)]
        errors=error_breakdown(truth,predictions,[0])['counts']
        self.assertEqual(errors['matched'],1)
        self.assertEqual(errors['duplicate_predictions'],1)
        self.assertEqual(errors['missing_without_near_prediction'],1)

    def test_unannotated_classes_are_not_counted_as_false_predictions(self):
        truth = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10]}]
        predictions = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10], 'confidence': .9},
                       {'class_id': 1, 'bbox_xyxy': [20, 20, 30, 30], 'confidence': .8}]
        counts, selected = scoped_counts(truth, predictions, [0], 2)
        self.assertEqual(counts, {'ground_truth': 1, 'matched': 1, 'missed': 0, 'extra_predictions': 0})
        self.assertEqual(len(selected), 1)

    def test_background_false_detection_is_counted_within_scope(self):
        truth = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10]}]
        predictions = [{'class_id': 0, 'bbox_xyxy': [20, 20, 30, 30], 'confidence': .8}]
        counts, _ = scoped_counts(truth, predictions, [0], 1)
        self.assertEqual(counts['missed'], 1)
        self.assertEqual(counts['extra_predictions'], 1)

    def test_source_of_training_crop_cannot_be_a_diagnostic_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.jpg'
            Image.new('RGB', (100, 100), 'white').save(source)
            classes = [{'id': 0, 'name': 'tank'}]
            diagnostic = {'role': 'same_recording_class_scoped_diagnostic', 'independent_test': False,
                          'classes': classes, 'images': [{'image': str(source), 'image_sha256': sha256(source),
                                                         'class_scope': [0], 'objects': []}]}
            training = {'classes': classes, 'accepted': [{'image_sha256': 'different-crop-hash',
                                                          'source_frame_sha256': sha256(source)}]}
            with self.assertRaisesRegex(ValueError, '裁剪来源'):
                validate_diagnostics(diagnostic, training)

    def test_crop_preserves_coordinates_and_normalizes_to_crop_size(self):
        objects = objects_for_crop([(0, [120, 50, 180, 100])], [100, 20, 200, 120],
                                   100, 100, [{'name': 'tank', 'display_name': '油箱'}])
        self.assertEqual(objects[0]['bbox_xyxy'], [20, 30, 80, 80])
        self.assertEqual(objects[0]['yolo_xywh'], [.5, .55, .6, .5])

    def test_boxes_outside_crop_are_rejected_instead_of_silently_clamped(self):
        with self.assertRaisesRegex(ValueError, '超出'):
            objects_for_crop([(0, [0, 0, 20, 20])], [10, 10, 30, 30], 20, 20,
                             [{'name': 'tank', 'display_name': '油箱'}])

    def test_review_rejects_old_random_seek_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'metadata.json').write_text(json.dumps({'read_mode': 'random_seek'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '顺序解码'):
                load_frames(folder)

    def test_review_rejects_timestamp_deviation(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'metadata.json').write_text(json.dumps({'read_mode': 'sequential_decoded_timestamp', 'fps': 30}), encoding='utf-8')
            with (folder / 'frames.csv').open('w', newline='', encoding='utf-8-sig') as handle:
                writer = csv.DictWriter(handle, fieldnames=['time_s', 'actual_time_s', 'frame_idx', 'image'])
                writer.writeheader()
                writer.writerow({'time_s': 150, 'actual_time_s': 296, 'frame_idx': 4498, 'image': 'frame.jpg'})
            with self.assertRaisesRegex(ValueError, '超过一帧'):
                load_frames(folder)


if __name__ == '__main__':
    unittest.main()
