import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from app.training.train_detector_trial import fit_counts, prepare_dataset, sha256, loss_snapshot


def seed_fixture(folder):
    (folder / 'images').mkdir(parents=True)
    (folder / 'labels').mkdir()
    image = folder / 'images/1.jpg'
    Image.new('RGB', (100, 80), 'white').save(image)
    (folder / 'labels/1.txt').write_text('0 0.3 0.5 0.4 0.5\n', encoding='utf-8')
    manifest = {'classes': [{'id': 0, 'name': 'tank', 'display_name': '油箱'}],
                'held': [], 'held_object_count': 0,
                'accepted': [{'image': str(image), 'image_sha256': sha256(image),
                              'objects': [{'class_id': 0, 'yolo_xywh': [.3, .5, .4, .5]}]}]}
    (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


class DetectorTrialTests(unittest.TestCase):
    def test_latest_loss_dictionary_is_json_serializable(self):
        losses = loss_snapshot({'box_loss': 1.2, 'cls_loss': 3.4})
        self.assertEqual(json.loads(json.dumps(losses)), {'box_loss': 1.2, 'cls_loss': 3.4})

    def test_seed_trial_replay_is_never_declared_independent_validation(self):
        import yaml
        with tempfile.TemporaryDirectory() as directory:
            seed = Path(directory) / 'seed'
            seed_fixture(seed)
            output = Path(directory) / 'trial'
            output.mkdir()
            dataset, images, classes, protocol = prepare_dataset(seed, output)
            definition = yaml.safe_load((dataset / 'data.yaml').read_text())
            self.assertEqual(definition['train'], definition['val'])
            self.assertFalse(protocol['independent_validation'])
            self.assertFalse(protocol['independent_test'])

    def test_changed_image_is_rejected_before_training(self):
        with tempfile.TemporaryDirectory() as directory:
            seed = Path(directory) / 'seed'
            seed_fixture(seed)
            Image.new('RGB', (100, 80), 'black').save(seed / 'images/1.jpg')
            with self.assertRaisesRegex(ValueError, '图片已改变'):
                prepare_dataset(seed, Path(directory) / 'trial')

    def test_pending_annotations_cannot_enter_trial(self):
        with tempfile.TemporaryDirectory() as directory:
            seed = Path(directory) / 'seed'
            manifest = seed_fixture(seed)
            manifest['held_object_count'] = 1
            (seed / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '待确认'):
                prepare_dataset(seed, Path(directory) / 'trial')

    def test_partial_class_annotations_cannot_train_other_objects_as_background(self):
        with tempfile.TemporaryDirectory() as directory:
            seed = Path(directory) / 'seed'
            manifest = seed_fixture(seed)
            manifest['completeness'] = 'partial_classes_only'
            manifest['training_eligible_alone'] = False
            (seed / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '部分类别'):
                prepare_dataset(seed, Path(directory) / 'trial')
            self.assertFalse((Path(directory) / 'trial/dataset').exists())

    def test_duplicate_predictions_cannot_match_one_object_twice(self):
        truth = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10]}]
        predictions = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10], 'confidence': score} for score in (.9, .8)]
        result = fit_counts(truth, predictions, 1)
        self.assertEqual(result, [{'gt': 1, 'matched': 1, 'predicted': 2}])

    def test_wrong_class_with_perfect_overlap_is_not_a_match(self):
        truth = [{'class_id': 0, 'bbox_xyxy': [0, 0, 10, 10]}]
        predictions = [{'class_id': 1, 'bbox_xyxy': [0, 0, 10, 10], 'confidence': .9}]
        self.assertEqual(sum(c['matched'] for c in fit_counts(truth, predictions, 2)), 0)


if __name__ == '__main__':
    unittest.main()
