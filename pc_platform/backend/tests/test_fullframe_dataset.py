import csv
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from app.dataset.build_fullframe_dataset import build, validate_records
from app.dataset.compare_detector_trials import validate_diagnostics
from app.dataset.import_object_annotations import CLASSES, parse_pair


def fixture(folder):
    classes = [{'id': index, 'name': name, 'display_name': display}
               for index, (name, display) in enumerate(CLASSES)]
    reference = folder / 'reference.json'
    reference.write_text(json.dumps({'classes': classes}), encoding='utf-8')
    frames = folder / 'frames'
    frames.mkdir()
    metadata = {'read_mode': 'sequential_decoded_timestamp', 'fps': 30, 'source_video': 'test.mp4'}
    (frames / 'metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
    records = []
    with (frames / 'frames.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['time_s','actual_time_s','frame_idx','image'])
        writer.writeheader()
        for time, status, role in ((0,'reviewed','train_candidate'), (2,'reviewed','reserved_diagnostic'),
                                   (4,'pending_identity','train_candidate'), (6,'rejected_quality','train_candidate')):
            name = f'frame_{time:07.2f}.jpg'
            Image.new('RGB', (544,960), (240-time,240-time,240-time)).save(frames / name)
            writer.writerow({'time_s': time, 'actual_time_s': time, 'frame_idx': time*30, 'image': name})
            records.append({'time': time, 'status': status, 'role': role, 'phase': '测试',
                            'objects': [[0,[10,20,70,90]]]})
    records[0]['context_objects'] = [{'class_id':10,'region_bbox':[100,200,200,300],
                                     'export_detection_box':False,'identity_source':'user_confirmed'}]
    records[2]['pending_regions'] = [{'bbox':[100,200,200,300],'reason':'材料待确认','candidate_classes':[7]}]
    config = {'reference_manifest': str(reference), 'source_review_frames': str(frames),
              'reserved_source_times': [2], 'coordinate_policy':'原图像素坐标',
              'user_confirmations': [], 'frames': records}
    path = folder / 'config.json'
    path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
    return path, config, classes


class FullframeDatasetTests(unittest.TestCase):
    def test_reserved_frames_cannot_be_reclassified_as_training(self):
        records = [{'time':2,'role':'train_candidate','status':'reviewed','objects':[]}]
        with self.assertRaisesRegex(ValueError, '保留诊断'):
            validate_records(records, [], [2])

    def test_unresolved_region_prevents_declaring_complete_labels(self):
        records = [{'time':0,'role':'train_candidate','status':'reviewed','objects':[],
                    'pending_regions':[{'bbox':[0,0,10,10]}]}]
        with self.assertRaisesRegex(ValueError, '待确认区域'):
            validate_records(records, [], [])

    def test_packaged_identity_cannot_be_exported_as_visible_object(self):
        records = [{'time':0,'role':'train_candidate','status':'reviewed','objects':[],
                    'context_objects':[{'class_id':0,'export_detection_box':True}]}]
        with self.assertRaisesRegex(ValueError, '包装内身份'):
            validate_records(records, [{'id':0}], [])

    def test_source_metadata_cannot_replace_detection_coordinates(self):
        records = [{'time':0,'role':'train_candidate','status':'reviewed',
                    'objects':[[0,[10,20,70,90]]],
                    'object_metadata':{'1':{'bbox_xyxy':[0,0,544,960]}}}]
        with self.assertRaisesRegex(ValueError, '不能覆盖'):
            validate_records(records, [{'id':0}], [])

    def test_user_provenance_and_partial_diagnostic_scope_survive_export(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, config, classes = fixture(folder)
            config['frames'][0]['occluded_classes'] = [0]
            config['frames'][0]['object_metadata'] = {'1':{'annotation_origin':'user_box',
                                                          'occlusion_origin':'user_confirmed'}}
            config['frames'][1]['diagnostic_class_scope'] = [0]
            path.write_text(json.dumps(config), encoding='utf-8')
            output = folder / 'export'
            payload = build(path, output)
            self.assertFalse(payload['frames'][1]['full_frame_coverage_reviewed'])
            train = json.loads((output/'training_ready/manifest.json').read_text(encoding='utf-8'))
            obj = train['accepted'][0]['objects'][0]
            self.assertEqual(obj['bbox_xyxy'], [10,20,70,90])
            self.assertEqual(obj['annotation_origin'], 'user_box')
            self.assertTrue(obj['occluded'])
            diagnostic = json.loads((output/'fullframe_diagnostics.json').read_text(encoding='utf-8'))
            self.assertEqual(diagnostic['images'][0]['class_scope'], [0])
            validate_diagnostics(diagnostic, train)

    def test_export_keeps_partial_and_reserved_labels_out_of_training(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path, config, classes = fixture(folder)
            output = folder / 'export'
            payload = build(path, output)
            self.assertEqual(payload['counts'], {'ready_train':1,'reserved':1,'pending':1,'rejected':1})
            self.assertEqual(len(list((output/'training_ready/images').glob('*.jpg'))), 1)
            self.assertEqual(len(list((output/'training_ready/labels').glob('*.txt'))), 1)
            self.assertEqual(len(list((output/'annotations_voc').glob('*.xml'))), 2)
            training = json.loads((output/'training_ready/manifest.json').read_text(encoding='utf-8'))
            diagnostic = json.loads((output/'fullframe_diagnostics.json').read_text(encoding='utf-8'))
            validate_diagnostics(diagnostic, training)
            # The confirmed but wrapped indicator remains contextual evidence,
            # with no detector box for its packaging envelope.
            label = (output/'training_ready/labels/frame_0000.00.txt').read_text()
            self.assertEqual(label.split()[0], '0')
            self.assertEqual(len(label.splitlines()), 1)
            pair = parse_pair(output/'images/frame_0000.00.jpg', output/'annotations_voc/frame_0000.00.xml')
            self.assertEqual(pair['objects'][0]['bbox_xyxy'], [10.,20.,70.,90.])
            self.assertEqual((output/'source_review_config.json').read_bytes(), path.read_bytes())
            with self.assertRaisesRegex(ValueError, '输出目录已存在'):
                build(path, output)


if __name__ == '__main__':
    unittest.main()
