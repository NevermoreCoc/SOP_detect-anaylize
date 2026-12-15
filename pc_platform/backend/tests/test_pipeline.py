"""One small synthetic end-to-end test; not an action-accuracy benchmark."""
import csv
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from app.project_config import ANNOTATION_COLUMNS, FEATURE_COLUMNS, FEATURE_VERSION

ROOT = Path(__file__).resolve().parents[1]


def load_script(filename, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PipelineTests(unittest.TestCase):
    def test_synthetic_train_checkpoint_and_no_hand_inference(self):
        checkpoint, result = self.train_and_infer(None)
        self.assertEqual(checkpoint['feature_version'], FEATURE_VERSION)
        self.assertEqual(checkpoint['input_size'], 126)

    def test_region_features_change_model_contract(self):
        checkpoint, result = self.train_and_infer(ROOT / 'examples/demo_regions.json')
        self.assertEqual(checkpoint['feature_version'], f'{FEATURE_VERSION}+wrist_region_v1')
        self.assertEqual(checkpoint['input_size'], 126 + 2 * (3 + 3))
        self.assertEqual([region['id'] for region in checkpoint['regions']], ['bin', 'fixture', 'output'])

    def test_incompatible_model_rejected_with_clear_message(self):
        inference = load_script('3_inference.py', 'inference_contract')
        base = {'feature_version': FEATURE_VERSION, 'sample_fps': 30.0, 'sequence_length': 30}
        self.assertEqual(inference.check_feature_contract(base), [])
        regions = [{'id': 'bin', 'polygon': [[0, 0], [1, 0], [1, 1]]}]
        for bad in ({**base, 'feature_version': 'old_v0'},
                    {**base, 'regions': regions},                                  # regions but old version
                    {**base, 'feature_version': f'{FEATURE_VERSION}+wrist_region_v1'},  # version but no regions
                    {**base, 'input_size': 140}):
            with self.assertRaisesRegex(ValueError, '不兼容|维度'):
                inference.check_feature_contract(bad)

    def train_and_infer(self, regions):
        import torch
        # Large CPU thread pools make this four-window smoke test needlessly slow.
        original_threads = torch.get_num_threads()
        torch.set_num_threads(1)
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                data_dir = path / 'data'
                data_dir.mkdir()
                videos = []
                for name in ('train', 'validation'):
                    video = path / f'{name}.avi'
                    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 30, (64, 64))
                    self.assertTrue(writer.isOpened())
                    for _ in range(120):
                        writer.write(np.zeros((64, 64, 3), dtype=np.uint8))
                    writer.release()
                    videos.append(video)
                    with (data_dir / f'annotation_{name}.csv').open('w', newline='', encoding='utf-8-sig') as handle:
                        table = csv.DictWriter(handle, fieldnames=ANNOTATION_COLUMNS)
                        table.writeheader()
                        for idx in range(120):
                            label = idx // 30
                            # Artificial vectors exercise training mechanics only.
                            row = {'source_video': str(video.resolve()), 'frame_idx': idx, 'timestamp_s': idx/30,
                                   'fps': 30, 'label': label, 'valid': 1, 'feature_version': FEATURE_VERSION}
                            row.update({key: .01 * (label + 1) for key in FEATURE_COLUMNS})
                            table.writerow(row)
                trainer = load_script('2_train_model.py', 'trainer_test')
                args = SimpleNamespace(
                    data_dir=data_dir, output=path/'training', audit_only=False,
                    config=ROOT/'examples/demo_sop.json', validation_video=[str(videos[1])],
                    model=path/'synthetic_model.pth', overwrite=False, epochs=1, batch_size=4, seed=42,
                    regions=regions,
                )
                trainer.train(args)
                checkpoint = torch.load(args.model, weights_only=True)
                self.assertEqual(checkpoint['labels'], [0, 1, 2, 3])
                self.assertFalse(set(checkpoint['train_videos']) & set(checkpoint['validation_videos']))
                inference = load_script('3_inference.py', 'inference_test')
                inference.run(SimpleNamespace(config=args.config, start=0, end=4, video=videos[1],
                                              model=args.model, output=path/'inference', preview=False))
                result = json.loads((path/'inference/report.json').read_text(encoding='utf-8'))
                self.assertEqual(result['status'], 'INDETERMINATE')
                self.assertEqual(result['observed_order'], [])
                self.assertEqual(result['uncertain_intervals'][0]['reason'], 'no_hand')
                self.assertTrue((path/'inference/predictions.csv').is_file())
                return checkpoint, result
        finally:
            torch.set_num_threads(original_threads)


if __name__ == '__main__':
    unittest.main()
