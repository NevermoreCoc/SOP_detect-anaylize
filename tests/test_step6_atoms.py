"""Step-6 rule facts and occurrence segmentation on synthetic boxes (not detector accuracy)."""
import unittest
from pathlib import Path

from sop_analysis import load_config
from sop_kernel import compile_legacy, evaluate, legacy_observation
from step6_atoms import coupling_identities, detect, dip_fact, load_rules, mark_fact, runs

ROOT = Path(__file__).resolve().parents[1]
CAN = [100, 100, 200, 200]          # upper half (mouth): y 100–150
PEN_IN = [150, 60, 170, 130]        # reaches the mouth
PEN_OUT = [300, 60, 320, 90]
INDICATOR = [10, 300, 40, 330]
NEAR, FAR = [30, 250, 60, 280], [400, 250, 430, 280]


def box(name, bbox, conf=.9):
    return {'class_name': name, 'confidence': conf, 'bbox_xyxy': bbox}


def frame(t, *preds):
    return {'source_time_s': t, 'predictions': list(preds)}


class Step6AtomTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_rules(ROOT / 'config/step6_atom_rules.v1.json')

    def dip_frames(self, pattern, start=0.0):
        """pattern: 'o' outside, 'i' inside, '?' pen missing."""
        pens = {'o': [box('paint_pen', PEN_OUT)], 'i': [box('paint_pen', PEN_IN)], '?': []}
        return [frame(start + k / 10, box('red_paint_can', CAN), *pens[c]) for k, c in enumerate(pattern)]

    def dips(self, pattern):
        events, _ = detect(self.dip_frames(pattern), self.rules, 'v')
        return [e for e in events if e.label == 14]

    def test_region_is_can_mouth_not_whole_can(self):
        self.assertTrue(dip_fact([box('red_paint_can', CAN), box('paint_pen', PEN_IN)], self.rules))
        low = [150, 160, 170, 190]   # touches only the lower half
        self.assertFalse(dip_fact([box('red_paint_can', CAN), box('paint_pen', low)], self.rules))
        self.assertIsNone(dip_fact([box('red_paint_can', CAN)], self.rules))

    def test_complete_in_and_out_counts_regardless_of_duration(self):
        short, long = self.dips('ooiiooo'), self.dips('oo' + 'i' * 60 + 'oo')
        self.assertEqual([(e.completed, e.completed_units) for e in short + long], [(True, 1), (True, 1)])
        self.assertAlmostEqual(short[0].end_s - short[0].start_s, .2)

    def test_single_frame_jitter_neither_enters_nor_splits(self):
        self.assertEqual(self.dips('oooiooo'), [])
        one = self.dips('ooiiiioiiiioo')
        self.assertEqual(len(one), 1)

    def test_missing_pen_frames_do_not_break_a_dip(self):
        self.assertEqual(len(self.dips('ooii????iioo')), 1)
        # Isolated outside frames separated by missing frames are not "consecutive".
        self.assertEqual(len(self.dips('ooiiio?o??o?iiioo')), 1)
        self.assertEqual(len(self.dips('ooi?ioo')), 0)

    def test_dip_without_seen_exit_or_entry_is_incomplete(self):
        no_exit = self.dips('ooiiii??')
        no_entry = self.dips('iiiioo')
        self.assertEqual([(e.completed, e.completed_units) for e in no_exit + no_entry], [(None, None), (None, None)])

    def test_repeated_dips_have_cumulative_units(self):
        self.assertEqual([e.completed_units for e in self.dips('ooiiooiioo')], [1, 2])

    def test_optional_overlap_minimum(self):
        rules = {**self.rules, 'dip': {**self.rules['dip'], 'minOverlapOfCan': .5}}
        self.assertFalse(dip_fact([box('red_paint_can', CAN), box('paint_pen', PEN_IN)], rules))

    def test_coupling_identity_needs_indicator_and_both_couplings(self):
        both = [box('level_indicator', INDICATOR), box('coupling_with_plug_and_nut', FAR),
                box('coupling_with_plug_and_nut', NEAR)]
        self.assertEqual([n for _, n in coupling_identities(both, self.rules)], ['coupling_A', 'coupling_B'])
        self.assertEqual(coupling_identities(both[1:], self.rules), [])
        self.assertEqual(coupling_identities(both[:2], self.rules), [])

    def test_mark_target_from_identity_or_unknown(self):
        scene = [box('level_indicator', INDICATOR), box('coupling_with_plug_and_nut', NEAR),
                 box('coupling_with_plug_and_nut', FAR)]
        self.assertEqual(mark_fact(scene + [box('paint_pen', [395, 240, 410, 260])], self.rules),
                         (True, 'coupling', 'coupling_B'))
        alone = [box('coupling_with_plug_and_nut', FAR), box('paint_pen', [395, 240, 410, 260])]
        self.assertEqual(mark_fact(alone, self.rules), (True, 'coupling', None))
        both = [box('level_indicator', [35, 270, 60, 300]), box('coupling_with_plug_and_nut', NEAR),
                box('paint_pen', [35, 260, 50, 290])]
        self.assertEqual(mark_fact(both, self.rules), (None, None, None))

    def test_marks_are_candidates_and_never_complete(self):
        scene = [box('level_indicator', INDICATOR), box('coupling_with_plug_and_nut', NEAR),
                 box('coupling_with_plug_and_nut', FAR)]
        pen_on = box('paint_pen', [395, 240, 410, 260])
        frames = [frame(k / 10, *scene, *([pen_on] if 2 <= k < 6 else [box('paint_pen', PEN_OUT)])) for k in range(9)]
        events, _ = detect(frames, self.rules, 'v')
        mark = next(e for e in events if e.label == 11)
        self.assertEqual((mark.status, mark.target_id, mark.completed), ('candidate', 'coupling_B', None))

    def test_candidates_cannot_complete_the_sop(self):
        events = self.dips('ooiioo')
        plan = compile_legacy(load_config(ROOT / 'config/sop.json'))
        observation = legacy_observation(events[0], load_config(ROOT / 'config/sop.json'))
        self.assertFalse(observation.trusted)
        result = evaluate(plan, [observation], 'v', 0, 1)
        self.assertFalse(next(r for r in result['requirements'] if r['label'] == 14)['completed'])

    def test_runs_reports_completeness(self):
        self.assertEqual(runs([0, 1, 2, 3, 4], [False, True, True, False, False], 2), [(1, 3, True)])

    def test_runs_max_unknown_closes_at_last_confirmed_frame(self):
        states = [False, True, True, None, None, None, True]
        self.assertEqual(runs(list(range(7)), states, 2), [(1, 7, False)])
        self.assertEqual(runs(list(range(7)), states, 2, max_unknown=2), [(1, 3, False)])


if __name__ == '__main__':
    unittest.main()
