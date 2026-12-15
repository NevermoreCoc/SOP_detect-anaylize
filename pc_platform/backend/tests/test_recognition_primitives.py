"""Frame primitives and run segmentation on synthetic boxes (not detector accuracy).

Ported from the step_rules / step6_atoms tests when those scripts were
replaced by recognition_engine (2026-10-19); same semantics.
"""
import unittest

from app.recognition.recognition_primitives import (Frame, contact, hand_motion, held, hold_occluded, identities, in_region, link,
                                    not_held, not_seen, occluded, picked_up, put_down, refine_runs, runs, seen, vote)

OBJECTS = {
    'wrench': {'model': 'parts', 'classes': ['torque_wrench']},
    'indicatorHead': {'model': 'heads', 'classes': ['wrench_head_indicator']},
    'indicator': {'model': 'parts', 'classes': ['level_indicator']},
    'coupling': {'model': 'parts', 'classes': ['coupling_with_plug_and_nut'], 'instances': 'multiple'},
    'pad': {'model': 'parts', 'classes': ['cleaning_pad']},
    'seal': {'model': 'parts', 'classes': ['tank_o_ring']},
    'pen': {'model': 'parts', 'classes': ['paint_pen'], 'keypoints': 'pens'},
    'can': {'model': 'parts', 'classes': ['red_paint_can']},
}
WRENCH, CAN = [100, 100, 200, 140], [100, 100, 200, 200]
INDICATOR, NEAR, FAR = [10, 300, 40, 330], [30, 250, 60, 280], [400, 250, 430, 280]


def box(name, bbox, conf=.9):
    return {'class_name': name, 'confidence': conf, 'bbox_xyxy': bbox}


def frame(*preds, grips=(), heads=(), pen=False):
    keypoints = {} if pen is False else {'pens': pen}
    return Frame(0, {'parts': list(preds), 'heads': list(heads)}, list(grips), keypoints, OBJECTS)


class HeldTests(unittest.TestCase):
    def test_held_requires_grip_on_object(self):
        p = {'allOf': ['wrench']}
        self.assertTrue(held(p, frame(box('torque_wrench', WRENCH), grips=[(150, 120)]), .25))
        self.assertFalse(held(p, frame(box('torque_wrench', WRENCH), grips=[(500, 500)]), .25))
        self.assertIsNone(held(p, frame(grips=[(150, 120)]), .25))
        self.assertIsNone(held(p, frame(box('torque_wrench', WRENCH)), .25))

    def test_any_of_and_not_held_separate_cleaning_from_install(self):
        preds = [box('cleaning_pad', [300, 300, 360, 340]), box('tank_o_ring', [380, 300, 440, 360])]
        both = [(330, 320), (410, 330)]
        self.assertTrue(held({'allOf': ['pad', 'seal']}, frame(*preds, grips=both), .25))
        self.assertFalse(not_held({'objects': ['pad']}, frame(*preds, grips=both), .25))
        self.assertTrue(not_held({'objects': ['pad']}, frame(*preds, grips=[(410, 330)]), .25))
        self.assertTrue(held({'anyOf': ['pad', 'wrench']}, frame(*preds, grips=[(330, 320)]), .25))

    def test_single_instance_object_uses_most_confident_box(self):
        f = frame(box('torque_wrench', [400, 400, 500, 440], .95), box('torque_wrench', WRENCH, .5), grips=[(150, 120)])
        self.assertFalse(held({'allOf': ['wrench']}, f, .25))


class ContactTests(unittest.TestCase):
    def test_contact_from_wrench_head(self):
        p = {'from': ['indicatorHead'], 'to': ['indicator']}
        head = box('wrench_head_indicator', [180, 130, 210, 160])
        self.assertTrue(contact(p, frame(box('level_indicator', [200, 150, 240, 200]), heads=[head]), .5)[0])
        apart = box('wrench_head_indicator', [100, 100, 120, 120])
        self.assertFalse(contact(p, frame(box('level_indicator', [200, 150, 240, 200]), heads=[apart]), .5)[0])
        self.assertIsNone(contact(p, frame(box('level_indicator', [200, 150, 240, 200])), .5)[0])
        self.assertIsNone(contact(p, frame(heads=[head]), .5)[0])

    def test_absent_target_policy(self):
        pen = box('paint_pen', [395, 240, 410, 260])
        self.assertIsNone(contact({'from': ['pen'], 'to': ['coupling']}, frame(pen), .5)[0])
        self.assertFalse(contact({'from': ['pen'], 'to': ['coupling'], 'absentTarget': 'notTouching'}, frame(pen), .5)[0])

    def test_hits_and_overlap_area(self):
        state, hits, area = contact({'from': ['pen'], 'to': ['coupling']},
                                    frame(box('paint_pen', [395, 240, 410, 260]), box('coupling_with_plug_and_nut', FAR),
                                          box('coupling_with_plug_and_nut', NEAR)), .5)
        self.assertTrue(state)
        self.assertEqual(hits, [('coupling', FAR)])
        self.assertEqual(area, 10 * 10)

    def test_tip_contact_uses_keypoints(self):
        p = {'from': ['pen'], 'to': ['coupling'], 'point': 'tip'}
        tip = {'cls': 0, 'box_conf': .9, 'tip': [410, 260, .9]}
        self.assertTrue(contact(p, frame(box('coupling_with_plug_and_nut', FAR), pen=tip), .5)[0])
        self.assertIsNone(contact(p, frame(box('coupling_with_plug_and_nut', FAR)), .5)[0])
        self.assertIsNone(contact(p, frame(box('coupling_with_plug_and_nut', FAR), pen={**tip, 'box_conf': .2}), .5)[0])


class RegionTests(unittest.TestCase):
    MOUTH = {'subject': 'pen', 'region': {'of': 'can', 'part': 'upperHalf'}}

    def test_region_is_can_mouth_not_whole_can(self):
        self.assertTrue(in_region(self.MOUTH, frame(box('red_paint_can', CAN), box('paint_pen', [150, 60, 170, 130])), .5))
        self.assertFalse(in_region(self.MOUTH, frame(box('red_paint_can', CAN), box('paint_pen', [150, 160, 170, 190])), .5))
        self.assertIsNone(in_region(self.MOUTH, frame(box('red_paint_can', CAN)), .5))

    def test_hidden_tip_in_mouth_is_dip_visible_tip_is_not(self):
        p = {'subject': 'pen', 'point': 'hiddenTip', 'region': {'of': 'can', 'part': 'upperHalf', 'rimMargin': .05}}
        hidden = {'cls': 1, 'box_conf': .9, 'tip': [150, 120, .9]}
        self.assertTrue(in_region(p, frame(box('red_paint_can', CAN), pen=hidden), .5))
        self.assertFalse(in_region(p, frame(box('red_paint_can', CAN), pen={**hidden, 'cls': 0}), .5))
        self.assertIsNone(in_region(p, frame(box('red_paint_can', CAN)), .5))   # no keypoint output: unknown
        self.assertIsNone(in_region(p, frame(box('red_paint_can', CAN), pen=None), .5))

    def test_hidden_tip_on_rim_counts_within_margin(self):
        p = {'subject': 'pen', 'point': 'hiddenTip', 'region': {'of': 'can', 'part': 'upperHalf', 'rimMargin': .05}}
        rim = {'cls': 1, 'box_conf': .9, 'tip': [150, 96, .9]}     # 4 px above the can, margin 5 px
        self.assertTrue(in_region(p, frame(box('red_paint_can', CAN), pen=rim), .5))
        far = {**rim, 'tip': [150, 80, .9]}
        self.assertFalse(in_region(p, frame(box('red_paint_can', CAN), pen=far), .5))
        no_margin = {**p, 'region': {**p['region'], 'rimMargin': 0}}
        self.assertFalse(in_region(no_margin, frame(box('red_paint_can', CAN), pen=rim), .5))


class IdentityAndRunTests(unittest.TestCase):
    RULE = {'rule': 'nearer_to', 'reference': 'indicator', 'nearer': 'coupling_A', 'farther': 'coupling_B'}

    def test_coupling_identity_needs_reference_and_both_couplings(self):
        both = frame(box('level_indicator', INDICATOR), box('coupling_with_plug_and_nut', FAR),
                     box('coupling_with_plug_and_nut', NEAR))
        self.assertEqual(identities(both, 'coupling', self.RULE), {tuple(NEAR): 'coupling_A', tuple(FAR): 'coupling_B'})
        self.assertEqual(identities(frame(box('coupling_with_plug_and_nut', FAR), box('coupling_with_plug_and_nut', NEAR)),
                                    'coupling', self.RULE), {})
        self.assertEqual(identities(frame(box('level_indicator', INDICATOR), box('coupling_with_plug_and_nut', FAR)),
                                    'coupling', self.RULE), {})

    def test_runs_reports_completeness(self):
        self.assertEqual(runs([0, 1, 2, 3, 4], [False, True, True, False, False], 2), [(1, 3, True)])

    def test_runs_jitter_and_unknown_frames(self):
        pattern = lambda s: [{'o': False, 'i': True, '?': None}[c] for c in s]
        count = lambda s: len(runs(list(range(len(s))), pattern(s), 2))
        self.assertEqual(count('oooiooo'), 0)
        self.assertEqual(count('ooiiiioiiiioo'), 1)
        self.assertEqual(count('ooii????iioo'), 1)
        self.assertEqual(count('ooi?ioo'), 0)
        self.assertEqual(runs(list(range(6)), pattern('iiiioo'), 2), [(0, 4, False)])

    def test_runs_max_unknown_closes_at_last_confirmed_frame(self):
        states = [False, True, True, None, None, None, True]
        self.assertEqual(runs(list(range(7)), states, 2), [(1, 7, False)])
        self.assertEqual(runs(list(range(7)), states, 2, max_unknown=2), [(1, 3, False)])


    def test_a_persisting_result_is_complete_without_an_observed_exit(self):
        states = [False, False, True, True, True]
        self.assertEqual(runs(list(range(5)), states, 2), [(2, 5, False)])
        self.assertEqual(runs(list(range(5)), states, 2, require_exit=False), [(2, 5, True)])
        self.assertEqual(runs(list(range(3)), [True, True, True], 2, require_exit=False), [(0, 3, False)],
                         'never seen outside: the entry itself was not observed')
        cut = runs(list(range(7)), [False, True, True, None, None, None, None], 2, max_unknown=2, require_exit=False)
        self.assertEqual(cut, [(1, 3, True)])

    def test_refine_merges_close_runs_then_drops_short_ones(self):
        times = [i / 10 for i in range(20)]
        spans = [(0, 3, True), (5, 8, True), (15, 16, True)]
        self.assertEqual(refine_runs(times, spans, 0.1), spans, 'unset changes nothing')
        self.assertEqual(refine_runs(times, spans, 0.1, merge_gap_s=0.2), [(0, 8, True), (15, 16, True)])
        self.assertEqual(refine_runs(times, spans, 0.1, merge_gap_s=0.1), spans, '0.2 s apart is not within 0.1 s')
        self.assertEqual(refine_runs(times, spans, 0.1, min_run_s=0.3), [(0, 3, True), (5, 8, True)])
        self.assertEqual(refine_runs(times, [(0, 3, True), (4, 6, False)], 0.1, merge_gap_s=0.5), [(0, 6, False)])
        self.assertEqual(refine_runs(times, [(18, 20, True)], 0.1, min_run_s=0.2), [(18, 20, True)],
                         'a run to the last frame lasts one step past it')

    def test_exit_can_need_more_frames_than_entry(self):
        pattern = lambda s: [{'o': False, 'i': True}[c] for c in s]  # noqa: E731
        states = pattern('ooiioiiioo')
        self.assertEqual(len(runs(list(range(10)), states, 2)), 1, 'one false frame is not a leave at debounce 2')
        self.assertEqual(runs(list(range(10)), states, 2, exit_debounce=1), [(2, 4, True), (5, 8, True)])
        self.assertEqual(runs(list(range(10)), states, 2, exit_debounce=2), runs(list(range(10)), states, 2),
                         'unset is the same as the entry debounce')

    def test_vote_smooths_single_flickers_and_keeps_unknown_when_nothing_is_seen(self):
        T, F, U = True, False, None
        self.assertEqual(vote([F, F, T, F, F], 3), [F, F, F, F, F], 'a lone true frame is outvoted')
        self.assertEqual(vote([T, T, F, T, T], 3), [T, T, T, T, T])
        self.assertEqual(vote([U, U, T, U], 3), [U, U, T, T], 'known frames only; none known is unknown')
        self.assertEqual(vote([T, F], 3), [T, T], 'a tie keeps the previous output')
        flicker = [F, F, T, T, F, T, T, F, F, F]
        self.assertEqual(len(runs(list(range(10)), flicker, 3)), 0, 'the flicker breaks the 3-frame streak')
        self.assertEqual(len(runs(list(range(10)), vote(flicker, 3), 3)), 1)

    def test_a_hand_over_the_last_seen_spot_hides_the_object(self):
        grip_on_seal = [(150, 120)]
        frames = [frame(box('tank_o_ring', WRENCH), grips=grip_on_seal), frame(grips=grip_on_seal), frame(grips=[(900, 900)]),
                  frame(), frame(grips=grip_on_seal)]
        self.assertEqual(occluded(frames, ['seal']), [False, True, False, False, True])
        self.assertEqual(occluded(frames, ['seal'], max_age=2), [False, True, False, False, False], 'too long ago')
        T, U = True, None
        self.assertEqual(hold_occluded([T, U, U, U], [False, True, True, True], 2), [T, T, T, U], 'held at most 2 frames')
        self.assertEqual(hold_occluded([T, U, U], [False, False, True], 5), [T, U, U], 'plain unknown ends the hold')
        self.assertEqual(hold_occluded([U, U], [True, True], 5), [U, U], 'nothing known yet: nothing to hold')


    def test_held_can_require_a_closed_hand(self):
        seal = box('tank_o_ring', WRENCH)
        loose = Frame(0, {'parts': [seal]}, [(150, 120)], {}, OBJECTS, hands=[{'grip': (150, 120), 'curl': 0.1}])
        tight = Frame(0, {'parts': [seal]}, [(150, 120)], {}, OBJECTS, hands=[{'grip': (150, 120), 'curl': 0.5}])
        self.assertTrue(held({'allOf': ['seal']}, loose, .05))
        self.assertFalse(held({'allOf': ['seal'], 'minCurl': 0.3}, loose, .05), 'an open hand touching it is not gripping')
        self.assertTrue(held({'allOf': ['seal'], 'minCurl': 0.3}, tight, .05))
        self.assertIsNone(held({'allOf': ['seal'], 'minCurl': 0.3}, frame(seal, grips=[(150, 120)]), .05), 'curl unknown')

    def test_picking_up_and_putting_down_are_changes_of_being_held(self):
        seal = box('tank_o_ring', WRENCH)
        on_table, in_hand, nothing = frame(seal, grips=[(600, 600)]), frame(seal, grips=[(150, 120)]), frame()
        params = {'objects': ['seal'], 'withinFrames': 3}
        states = lambda frames, fn: [fn(params, f, .05) for f in link(frames)]  # noqa: E731
        seq = [on_table, on_table, in_hand, in_hand, in_hand, in_hand, on_table, on_table]
        seq = [frame(seal, grips=f.grips) for f in seq]     # fresh frames: link() chains them
        self.assertEqual(states(seq, picked_up), [False, False, True, True, True, False, False, False])
        seq = [frame(seal, grips=f.grips) for f in seq]
        self.assertEqual(states(seq, put_down), [None, False, False, False, False, False, True, True], 'no history yet: unknown')
        self.assertEqual(states([frame(), frame(seal, grips=[(150, 120)])], picked_up), [None, None],
                         'nothing seen before: cannot tell a pick-up from holding all along')

    def test_hand_motion_is_relative_to_the_object(self):
        def frames(grips, boxes):
            return link([frame(box('tank_o_ring', b), grips=[g]) for g, b in zip(grips, boxes)])
        still_box = [WRENCH] * 6
        wiping = [(110, 120), (190, 120)] * 3
        params = {'near': ['seal'], 'withinFrames': 6, 'minSpeed': 0.2}
        self.assertTrue(hand_motion(params, frames(wiping, still_box)[-1]))
        self.assertTrue(hand_motion({**params, 'minBackAndForth': 3}, frames(wiping, still_box)[-1]), 'back and forth')
        stroke = [(105 + 15 * k, 120) for k in range(6)]
        self.assertFalse(hand_motion({**params, 'minSpeed': 0.05, 'minBackAndForth': 3}, frames(stroke, still_box)[-1]),
                         'one straight stroke is not back and forth')
        moving = [[100 + 30 * k, 100, 200 + 30 * k, 140] for k in range(6)]
        carried = [(150 + 30 * k, 120) for k in range(6)]
        self.assertFalse(hand_motion(params, frames(carried, moving)[-1]), 'hand and object moving together')
        self.assertIsNone(hand_motion(params, link([frame(grips=[(1, 1)]) for _ in range(6)])[-1]), 'object never seen')


class SeenTests(unittest.TestCase):
    def test_seen_and_not_seen_are_never_unknown(self):
        seal = box('tank_o_ring', [0, 0, 10, 10])
        self.assertIs(seen({'objects': ['seal', 'pad']}, frame(seal)), True)
        self.assertIs(seen({'objects': ['seal']}, frame()), False)
        self.assertIs(not_seen({'objects': ['seal']}, frame()), True)
        self.assertIs(not_seen({'objects': ['seal', 'pad']}, frame(seal)), False)


if __name__ == '__main__':
    unittest.main()
