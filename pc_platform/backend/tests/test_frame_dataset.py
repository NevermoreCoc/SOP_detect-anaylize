"""Per-frame labels and features for a frame-wise step model, from synthetic frames and truth."""
import unittest

import app.dataset.frame_dataset as fd
from app.recognition.recognition_primitives import Frame

OBJECTS = {'pad': {'model': 'parts', 'classes': ['pad']}, 'tank': {'model': 'parts', 'classes': ['tank']}}
SIZE = (1000, 500)


def frame(t, pad=None, hands=()):
    predictions = {'parts': [{'class_name': 'pad', 'bbox_xyxy': pad, 'confidence': 0.9}] if pad else []}
    hand_list = [{'grip': g, 'wrist': w, 'curl': c} for g, w, c in hands]
    return Frame(t, predictions, [h['grip'] for h in hand_list], {}, OBJECTS, hand_list)


class LabelTests(unittest.TestCase):
    times = [round(0.1 * i, 1) for i in range(20)]

    def test_frames_take_their_segment_and_the_rest_of_the_reviewed_range_is_none(self):
        rows = [{'check': 'wipe', 'target': 'seal', 'start_s': 0.3, 'end_s': 0.8, 'occluded': True}]
        labels = fd.frame_labels(self.times, rows, [{'start_s': 0.0, 'end_s': 1.5}])
        self.assertEqual([x['label'] for x in labels[:10]], ['none'] * 3 + ['wipe'] * 5 + ['none'] * 2)
        self.assertEqual((labels[3]['target'], labels[3]['occluded']), ('seal', 1))
        self.assertEqual([i for i, x in enumerate(labels) if x['completion']], [8], 'completion on the frame at the segment end')
        self.assertEqual((labels[16]['label'], labels[16]['reviewed']), ('', 0), 'outside every reviewed range: unknown')

    def test_a_segment_ending_past_the_frames_completes_on_the_last_frame(self):
        labels = fd.frame_labels(self.times, [{'check': 'dip', 'start_s': 1.5, 'end_s': 9.0}], [{'start_s': 0, 'end_s': 9}])
        self.assertEqual(labels[-1]['completion'], 1)
        self.assertEqual(labels[-1]['label'], 'dip')


class FeatureTests(unittest.TestCase):
    def test_objects_hands_and_states_in_a_fixed_order(self):
        frames = [frame(0.0, pad=[100, 100, 300, 200], hands=[((600, 250), (650, 400), 0.3), ((200, 150), None, None)]),
                  frame(0.1)]
        columns, table = fd.build(frames, SIZE, ['pad', 'tank'], {'wipe': [True, None]},
                                  [{'check': 'wipe', 'start_s': 0.0, 'end_s': 0.1}], [{'start_s': 0, 'end_s': 0.2}])
        row = dict(zip(columns, table[0]))
        self.assertEqual([row[f'obj:pad:{k}'] for k in ('present', 'cx', 'cy', 'w', 'h', 'conf')], [1, 0.2, 0.3, 0.2, 0.2, 0.9])
        self.assertEqual(row['obj:tank:present'], 0)
        self.assertEqual(row['hands:count'], 2)
        self.assertEqual((row['hand0:gx'], row['hand0:wx'], row['hand0:curl']), (0.2, 0, 0), 'left hand first; missing wrist and curl are 0')
        self.assertEqual((row['hand1:gx'], row['hand1:wy'], row['hand1:curl']), (0.6, 0.8, 0.3))
        self.assertEqual((row['state:wipe'], row['label'], row['completion']), (1, 'wipe', 0))
        empty = dict(zip(columns, table[1]))
        self.assertEqual((empty['state:wipe'], empty['hand0:present'], empty['label'], empty['completion']), ('', 0, 'none', 1))
        self.assertEqual(len(columns), len(table[0]))
        self.assertEqual(fd.label_counts(table), {'wipe': 1, 'none': 1})


class ManifestTests(unittest.TestCase):
    def test_splits_follow_purpose_and_a_recording_never_lands_in_two(self):
        entries = [{'run': 'a', 'videoSha256': 'x' * 64, 'purpose': 'training'}, {'run': 'b', 'videoSha256': 'y' * 64, 'purpose': 'test'},
                   {'run': 'c', 'videoSha256': 'z' * 64, 'purpose': ''}]
        self.assertEqual(fd.manifest(entries)['splits'], {'train': ['a'], 'test': ['b'], 'unassigned': ['c']})
        with self.assertRaisesRegex(ValueError, '两个划分'):
            fd.manifest(entries + [{'run': 'd', 'videoSha256': 'x' * 64, 'purpose': 'test'}])


if __name__ == '__main__':
    unittest.main()
