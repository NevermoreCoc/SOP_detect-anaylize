"""Identity stability analysis on synthetic frames: track linking, decidability, label flips."""
import unittest

from app.video.identity_stability import link_tracks, stability
from app.recognition.recognition_primitives import Frame
from tests.test_recognition_primitives import OBJECTS, box

RULE = {'rule': 'nearer_to', 'reference': 'indicator', 'nearer': 'coupling_A', 'farther': 'coupling_B'}
LEFT, RIGHT = [30, 250, 60, 280], [400, 250, 430, 280]


def frame(t, *boxes, indicator=None):
    preds = [box('coupling_with_plug_and_nut', b) for b in boxes]
    if indicator:
        preds.append(box('level_indicator', indicator))
    return Frame(t, {'parts': preds}, [], {}, OBJECTS)


class StabilityTests(unittest.TestCase):
    def test_boxes_are_linked_by_overlap_and_new_parts_get_new_tracks(self):
        nudged = [32, 251, 62, 281]
        linked = link_tracks([frame(0, LEFT, RIGHT), frame(.1, nudged, RIGHT), frame(.2, [200, 50, 230, 80])], 'coupling')
        self.assertEqual([[tid for tid, _ in row] for row in linked], [[0, 1], [0, 1], [2]])

    def test_a_turn_that_swaps_which_part_is_nearer_shows_as_flips(self):
        near_left, near_right = [0, 300, 20, 320], [440, 300, 460, 320]
        steady = [frame(k / 10, LEFT, RIGHT, indicator=near_left) for k in range(3)]
        turned = [frame(.3 + k / 10, LEFT, RIGHT, indicator=near_right) for k in range(2)]
        hidden = [frame(.5, LEFT, RIGHT)]
        result = stability(steady + turned + hidden, 'coupling', RULE)
        self.assertEqual((result['framesWithObject'], result['framesDecided']), (6, 5), 'no indicator: undecidable')
        self.assertEqual(result['totalFlips'], 2, 'both parts renamed when the indicator side changed')
        self.assertEqual({f['at_s'] for f in result['flips']}, {0.3})
        self.assertEqual(result['tracks'][0]['labels'], {'coupling_A': 3, 'coupling_B': 2})


if __name__ == '__main__':
    unittest.main()
