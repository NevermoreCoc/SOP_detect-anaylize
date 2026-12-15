import csv
import tempfile
import unittest
from pathlib import Path

from app.dataset.annotation_data import build_sequences, load_groups, split_by_video, video_id
from app.project_config import ANNOTATION_COLUMNS, FEATURE_COLUMNS, FEATURE_VERSION, sample_due


def rows(count=60, fps=30):
    return [{'source_video': video_id('video.mp4'), 'frame_idx': idx, 'timestamp_s': idx/fps,
             'fps': fps, 'label': 1, 'valid': 1, 'features': [0.1] * 126} for idx in range(count)]


class AnnotationTests(unittest.TestCase):
    def test_60_fps_and_30_fps_have_same_temporal_window_count(self):
        x30, _ = build_sequences(rows(60, 30))
        x60, _ = build_sequences(rows(120, 60))
        self.assertEqual(len(x30), 31)
        self.assertEqual(len(x30), len(x60))

    def test_sampling_uses_frame_time(self):
        self.assertEqual([idx for idx in range(8) if sample_due(idx, 60)], [0, 2, 4, 6])

    def test_gap_cannot_form_fake_continuous_window(self):
        data = rows(31)
        del data[15]
        self.assertEqual(build_sequences(data)[0], [])

    def test_no_hand_breaks_window_even_when_label_stays_same(self):
        data = rows(59)
        data[29]['valid'] = 0
        self.assertEqual(build_sequences(data)[0], [])

    def test_label_transition_is_not_a_homogeneous_window(self):
        data = rows(50)
        for row in data[25:]:
            row['label'] = 2
        self.assertEqual(build_sequences(data)[0], [])

    def test_video_level_split_never_shares_source(self):
        groups = {video_id('train.mp4'): rows(), video_id('val.mp4'): rows()}
        training, validation = split_by_video(groups, ['val.mp4'])
        self.assertFalse(set(training) & set(validation))

    def test_one_video_cannot_be_both_training_and_validation(self):
        with self.assertRaises(ValueError):
            split_by_video({video_id('video.mp4'): rows()}, ['video.mp4'])

    def test_old_csv_is_retained_but_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'annotation_old.csv'
            path.write_text('label,feat_0\n1,0.1\n', encoding='utf-8')
            groups, notes = load_groups(directory)
            self.assertEqual(groups, {})
            self.assertEqual(len(notes), 1)
            self.assertTrue(path.is_file())

    def write_annotation(self, path, data):
        with path.open('w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.DictWriter(handle, fieldnames=ANNOTATION_COLUMNS)
            writer.writeheader()
            for row in data:
                item = {key: value for key, value in row.items() if key != 'features'}
                item['feature_version'] = FEATURE_VERSION
                item.update(zip(FEATURE_COLUMNS, row['features']))
                writer.writerow(item)

    def test_new_csv_round_trip_has_time_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_annotation(Path(directory) / 'annotation_new.csv', rows())
            groups, notes = load_groups(directory)
            self.assertEqual(notes, [])
            self.assertEqual(len(groups[video_id('video.mp4')]), 60)

    def test_conflicting_annotation_of_same_frame_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_annotation(Path(directory) / 'annotation_a.csv', rows())
            changed = rows()
            changed[1]['label'] = 2
            self.write_annotation(Path(directory) / 'annotation_b.csv', changed)
            with self.assertRaisesRegex(ValueError, '冲突'):
                load_groups(directory)


if __name__ == '__main__':
    unittest.main()
