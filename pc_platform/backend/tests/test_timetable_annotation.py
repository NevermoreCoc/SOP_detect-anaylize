import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.dataset.annotation_data import load_groups, video_id, write_annotation_csv
from app.project_config import ANNOTATION_COLUMNS
from app.video.timetable_annotation import (Interval, annotate_frames, frame_labels, parse_time, read_timetable,
                                  summarize)

LABELS = {'0': '空闲', '1': '取件', '2': '操作', '3': None}


def write_table(directory, rows, fields=('source_video', 'cycle', 'step_label', 'step_name', 'start_s', 'end_s')):
    path = Path(directory) / 'timetable.csv'
    with path.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(rows)
    return path


def row(start, end, label='1', name='', video='v.mp4', cycle='1'):
    return {'source_video': video, 'cycle': cycle, 'step_label': label, 'step_name': name,
            'start_s': start, 'end_s': end}


class FakeReader:
    def __init__(self, count):
        self.count, self.position, self.decoded = count, 0, []

    def grab(self):
        self.position += 1
        return self.position <= self.count

    def read(self):
        idx = self.position
        self.position += 1
        if idx >= self.count:
            return False, None
        self.decoded.append(idx)
        return True, idx


class FakeProcessor:
    """Frames 0-9 have a right hand at x=0.5; later frames have no hand."""

    def __init__(self):
        self.resets = 0

    def process_frame(self, frame):
        return frame

    def extract_features(self, frame):
        return [0.01] * 126 if frame < 10 else None

    def detection_metadata(self, frame):
        hand = frame < 10
        return {'valid': int(hand), 'left_present': 0, 'right_present': int(hand),
                'left_wrist_x': '', 'left_wrist_y': '',
                'right_wrist_x': .5 if hand else '', 'right_wrist_y': .5 if hand else ''}

    def reset(self):
        self.resets += 1


class TimetableTests(unittest.TestCase):
    def test_time_formats(self):
        self.assertEqual(parse_time('12.5'), 12.5)
        self.assertEqual(parse_time('1:02.5'), 62.5)
        self.assertEqual(parse_time('0:01:02'), 62)
        for bad in ('', '1:75', 'nan', '-1', 'abc'):
            with self.assertRaises(ValueError):
                parse_time(bad)

    def test_step_name_maps_through_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_table(directory, [row('0', '1', label='', name='操作'), row('1', '2', label='1', name='取件')])
            intervals = read_timetable(path, LABELS)
            self.assertEqual([item.label for item in intervals], [2, 1])

    def test_step_name_must_exist_and_agree_with_label(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, '不在 SOP 配置'):
                read_timetable(write_table(directory, [row('0', '1', label='', name='未知')]), LABELS)
            with self.assertRaisesRegex(ValueError, '不一致'):
                read_timetable(write_table(directory, [row('0', '1', label='1', name='操作')]), LABELS)

    def test_only_label_column_is_enough(self):
        with tempfile.TemporaryDirectory() as directory:
            fields = ('source_video', 'cycle', 'step_label', 'start_s', 'end_s')
            path = write_table(directory, [{k: v for k, v in row('0', '1').items() if k in fields}], fields)
            self.assertEqual(read_timetable(path)[0].label, 1)

    def test_missing_columns_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            fields = ('source_video', 'cycle', 'start_s', 'end_s')
            path = write_table(directory, [{k: v for k, v in row('0', '1').items() if k in fields}], fields)
            with self.assertRaisesRegex(ValueError, 'step_label'):
                read_timetable(path)

    def test_overlap_and_reversed_intervals_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, '重叠'):
                read_timetable(write_table(directory, [row('0', '2'), row('1.5', '3', label='2')]))
            with self.assertRaisesRegex(ValueError, '第 2 行'):
                read_timetable(write_table(directory, [row('2', '1')]))
        # Different videos may share the same seconds.
        with tempfile.TemporaryDirectory() as directory:
            path = write_table(directory, [row('0', '2'), row('0', '2', video='other.mp4')])
            self.assertEqual(len(read_timetable(path)), 2)

    def test_frame_labels_are_half_open_and_leave_gaps_uncovered(self):
        items = [Interval('v', '1', 1, 1.0, 1.5, 2), Interval('v', '1', 2, 2.0, 2.1, 3)]
        labels = frame_labels(items, 60, 600)
        self.assertEqual(min(k for k, v in labels.items() if v == 1), 60)
        self.assertEqual(max(k for k, v in labels.items() if v == 1), 89)
        self.assertEqual(sorted(k for k, v in labels.items() if v == 2), list(range(120, 126)))
        self.assertNotIn(100, labels)  # gap between steps is not idle, just absent

    def test_frame_labels_reject_out_of_range_and_empty(self):
        with self.assertRaisesRegex(ValueError, '超过视频长度'):
            frame_labels([Interval('v', '1', 1, 0, 30, 2)], 30, 300)
        with self.assertRaisesRegex(ValueError, '太短'):
            frame_labels([Interval('v', '1', 1, 1.001, 1.002, 2)], 30, 300)

    def test_annotate_frames_runs_detection_only_on_labelled_frames(self):
        reader, processor = FakeReader(40), FakeProcessor()
        labels = {**{idx: 1 for idx in range(5, 15)}, **{idx: 2 for idx in range(20, 25)}}
        rows = annotate_frames(reader, labels, processor, 'video.mp4', 30)
        self.assertEqual(reader.decoded, sorted(labels))
        self.assertEqual(processor.resets, 1)  # gap 15-19 breaks tracking
        self.assertEqual([r['frame_idx'] for r in rows], sorted(labels))
        self.assertEqual(rows[0]['right_wrist_x'], .5)
        self.assertEqual(summarize(rows), {1: {'frames': 10, 'valid_frames': 5}, 2: {'frames': 5, 'valid_frames': 0}})
        no_hand = [r for r in rows if r['frame_idx'] == 20][0]
        self.assertEqual(no_hand['valid'], 0)
        self.assertEqual(no_hand['feat_0'], 0.0)

    def test_truncated_video_raises(self):
        with self.assertRaisesRegex(ValueError, '提前中断'):
            annotate_frames(FakeReader(10), {20: 1}, FakeProcessor(), 'video.mp4', 30)

    def test_output_has_collector_format_and_loads_for_training(self):
        rows = annotate_frames(FakeReader(40), {idx: 1 for idx in range(10)}, FakeProcessor(), 'video.mp4', 30)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'annotation_timetable.csv'
            write_annotation_csv(path, rows)
            with path.open(newline='', encoding='utf-8-sig') as handle:
                self.assertEqual(csv.DictReader(handle).fieldnames, ANNOTATION_COLUMNS)
            groups, notes = load_groups(directory)
            self.assertEqual(notes, [])
            self.assertEqual(len(groups[video_id('video.mp4')]), 10)


class TimetableScriptTests(unittest.TestCase):
    """Runs real OpenCV + MediaPipe on a synthetic blank video (no hands expected)."""

    def test_script_writes_annotation_for_covered_frames_only(self):
        import importlib
        import cv2
        import numpy as np
        script = importlib.import_module('app.video.timetable_annotator')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            writer = cv2.VideoWriter(str(path / 'blank.avi'), cv2.VideoWriter_fourcc(*'MJPG'), 30, (64, 64))
            for _ in range(60):
                writer.write(np.zeros((64, 64, 3), dtype=np.uint8))
            writer.release()
            table = write_table(directory, [row('0.5', '1.0', video='blank.avi')])
            args = SimpleNamespace(timetable=table, config=path / 'missing.json', video_dir=None,
                                   output_dir=path / 'data', dry_run=True)
            self.assertEqual(script.run(args), [])
            self.assertFalse((path / 'data').exists())
            args.dry_run = False
            [output] = script.run(args)
            groups, _ = load_groups(path / 'data')
            frames = groups[video_id(path / 'blank.avi')]
            self.assertEqual([r['frame_idx'] for r in frames], list(range(15, 30)))
            self.assertTrue(all(r['valid'] == 0 for r in frames))
            self.assertTrue(output.name.startswith('annotation_timetable_blank_'))


if __name__ == '__main__':
    unittest.main()
