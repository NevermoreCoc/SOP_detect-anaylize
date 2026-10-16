"""Pen keypoint annotation parsing, YOLO-pose labels, dataset build and tip facts (synthetic)."""
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from build_pen_keypoint_dataset import build
from pen_keypoints import group_instances, pen_box, read_points, tip_in_region, tip_on_box, yolo_pose_line
from step6_atoms import detect, load_rules

ROOT = Path(__file__).resolve().parents[1]
CAN = [100, 100, 200, 200]


def write_csv(path, rows, header=False):
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle)
        if header:
            writer.writerow(['label_name', 'point_x', 'point_y', 'image_name', 'image_width', 'image_height'])
        writer.writerows(rows)


class AnnotationTests(unittest.TestCase):
    def parse(self, rows, header=False):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'points.csv'
            write_csv(path, rows, header)
            return group_instances(read_points(path))

    def test_hidden_tip_becomes_class_one_and_both_points_supervised(self):
        item = self.parse([['pen_tip_hidden', 150, 120, 'a.jpg', 544, 960], ['pen_tail', 170, 40, 'a.jpg', 544, 960]],
                          header=True)['a.jpg']
        line = yolo_pose_line(item, pen_box(item))
        parts = line.split()
        self.assertEqual(parts[0], '1')
        self.assertEqual((parts[7], parts[10]), ('2', '2'))

    def test_missing_tail_is_unlabeled_keypoint(self):
        item = self.parse([['pen_tip', 150, 120, 'a.jpg', 544, 960]])['a.jpg']
        parts = yolo_pose_line(item, pen_box(item)).split()
        self.assertEqual((parts[0], parts[7], parts[10]), ('0', '2', '0'))

    def test_invalid_annotations_rejected(self):
        with self.assertRaisesRegex(ValueError, '多个tip'):
            self.parse([['pen_tip', 1, 1, 'a.jpg', 10, 10], ['pen_tip_hidden', 2, 2, 'a.jpg', 10, 10]])
        with self.assertRaisesRegex(ValueError, '缺少笔头'):
            self.parse([['pen_tail', 1, 1, 'a.jpg', 10, 10]])
        with self.assertRaisesRegex(ValueError, '未知标签'):
            self.parse([['tip', 1, 1, 'a.jpg', 10, 10]])
        with self.assertRaisesRegex(ValueError, '越界'):
            self.parse([['pen_tip', 11, 1, 'a.jpg', 10, 10]])

    def test_box_joins_detector_box_and_points(self):
        item = {'tip': (150, 120, 2), 'tail': (170, 40, 2), 'width': 544, 'height': 960, 'tip_hidden': True}
        box = pen_box(item, [140, 30, 180, 110], min_margin=0, margin_ratio=0)
        self.assertEqual(box, [140, 30, 180, 120])


class DatasetBuildTests(unittest.TestCase):
    def test_unlabeled_frames_need_explicit_acceptance_and_fingerprints_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / 'src/图片').mkdir(parents=True)
            rows = []
            for name in ('frame_0001.00.jpg', 'frame_0002.00.jpg'):
                data = name.encode()
                (folder / 'src/图片' / name).write_bytes(data)
                rows.append([name, name[6:13], '其他', '等间隔', hashlib.sha256(data).hexdigest()])
            write_csv(folder / 'src/selection.csv', [['image', 'time_s', 'manual_action', 'reason', 'sha256']] + rows)
            write_csv(folder / 'points.csv', [['pen_tip_hidden', 150, 120, 'frame_0001.00.jpg', 544, 960]])
            with self.assertRaisesRegex(ValueError, 'unlabeled'):
                build(folder / 'src', folder / 'points.csv', None, folder / 'out1')
            excluded = build(folder / 'src', folder / 'points.csv', None, folder / 'out4', 'exclude')
            self.assertEqual(excluded['excluded_unjudgeable'], ['frame_0002.00.jpg'])
            self.assertFalse((folder / 'out4/images/train/frame_0002.00.jpg').exists())
            manifest = build(folder / 'src', folder / 'points.csv', None, folder / 'out2', 'negative')
            self.assertEqual([r['labeled'] for r in manifest['images']], [True, False])
            self.assertEqual((folder / 'out2/labels/train/frame_0002.00.txt').read_text(encoding='utf-8'), '')
            self.assertIn('kpt_shape: [2, 3]', (folder / 'out2/data.yaml').read_text(encoding='utf-8'))
            (folder / 'src/图片/frame_0002.00.jpg').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, '指纹'):
                build(folder / 'src', folder / 'points.csv', None, folder / 'out3', 'negative')


class SplitTests(unittest.TestCase):
    def test_time_block_validation_split(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / 'src/图片').mkdir(parents=True)
            rows, points = [], []
            for k, name in enumerate(('frame_0001.00.jpg', 'frame_0009.00.jpg')):
                (folder / 'src/图片' / name).write_bytes(name.encode())
                rows.append([name, f'{1 + 8 * k}.00', '其他', '等间隔', hashlib.sha256(name.encode()).hexdigest()])
                points.append(['pen_tip', 10, 10, name, 100, 100])
            write_csv(folder / 'src/selection.csv', [['image', 'time_s', 'manual_action', 'reason', 'sha256']] + rows)
            write_csv(folder / 'points.csv', points)
            manifest = build(folder / 'src', folder / 'points.csv', None, folder / 'out', val_from=5)
            self.assertEqual([r['split'] for r in manifest['images']], ['train', 'val'])
            self.assertIn('val: images/val', (folder / 'out/data.yaml').read_text(encoding='utf-8'))


class TipFactTests(unittest.TestCase):
    def pen(self, cls, x, y, conf=.9):
        return {'cls': cls, 'box_conf': conf, 'tip': [x, y, .9]}

    def test_hidden_tip_in_mouth_is_dip_visible_tip_on_rim_is_not(self):
        mouth = [100, 100, 200, 150]
        self.assertTrue(tip_in_region(self.pen(1, 150, 120), mouth, .5))
        self.assertFalse(tip_in_region(self.pen(0, 150, 105), mouth, .5))
        self.assertFalse(tip_in_region(self.pen(1, 150, 300), mouth, .5))
        self.assertIsNone(tip_in_region(self.pen(1, 150, 120, conf=.2), mouth, .5))
        self.assertIsNone(tip_in_region(None, mouth, .5))

    def test_tip_on_box(self):
        self.assertTrue(tip_on_box(self.pen(0, 5, 5), [0, 0, 10, 10], .5))
        self.assertFalse(tip_on_box(self.pen(0, 15, 5), [0, 0, 10, 10], .5))

    def test_step6_pen_tip_mode_uses_keypoints_and_unknown_frames(self):
        rules = {**load_rules(ROOT / 'config/step6_atom_rules.v1.json'), 'evidence': 'pen_tip'}
        frames = [{'source_time_s': k / 10, 'predictions': [{'class_name': 'red_paint_can', 'confidence': .9,
                                                             'bbox_xyxy': CAN}]} for k in range(8)]
        hidden = {'cls': 1, 'box_conf': .9, 'tip': [150, 120, .9], 'tail': [170, 40, .9], 'box': [140, 30, 180, 125]}
        rim = {**hidden, 'cls': 0}
        pens = [rim, rim, hidden, hidden, rim, rim, rim, rim]
        keypoints = {round(k / 10, 3): {'pen': pen} for k, pen in enumerate(pens)}
        events, _ = detect(frames, rules, 'v', pen_keypoints=keypoints)
        dips = [e for e in events if e.label == 14]
        self.assertEqual([(e.start_s, e.completed) for e in dips], [(0.2, True)])
        with self.assertRaisesRegex(ValueError, 'pen-keypoints'):
            detect(frames, rules, 'v')

    def test_hidden_tip_on_rim_counts_within_margin(self):
        from step6_atoms import dip_fact_tip
        rules = load_rules(ROOT / 'config/step6_atom_rules.v1.json')
        preds = [{'class_name': 'red_paint_can', 'confidence': .9, 'bbox_xyxy': CAN}]
        rim = {'cls': 1, 'box_conf': .9, 'tip': [150, 96, .9]}
        self.assertTrue(dip_fact_tip(preds, rim, rules))
        far = {'cls': 1, 'box_conf': .9, 'tip': [150, 80, .9]}
        self.assertFalse(dip_fact_tip(preds, far, rules))
        no_margin = {**rules, 'keypoints': {**rules['keypoints'], 'rimMarginRatio': 0}}
        self.assertFalse(dip_fact_tip(preds, rim, no_margin))


if __name__ == '__main__':
    unittest.main()
