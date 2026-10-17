"""Held-object step rules on synthetic boxes and grips (not detector accuracy)."""
import unittest

from step_rules import detect, rule_fact

WRENCH = [100, 100, 200, 140]
COUPLING = [190, 120, 230, 160]
PAD, RING = [300, 300, 360, 340], [380, 300, 440, 360]


def box(name, bbox):
    return {'class_name': name, 'confidence': .9, 'bbox_xyxy': bbox}


class RuleFactTests(unittest.TestCase):
    def test_held_requires_grip_on_tool(self):
        rule = {'held': ['torque_wrench']}
        self.assertTrue(rule_fact(rule, [box('torque_wrench', WRENCH)], [(150, 120)], .25))
        self.assertFalse(rule_fact(rule, [box('torque_wrench', WRENCH)], [(500, 500)], .25))
        self.assertIsNone(rule_fact(rule, [], [(150, 120)], .25))
        self.assertIsNone(rule_fact(rule, [box('torque_wrench', WRENCH)], [], .25))

    def test_touch_target(self):
        rule = {'held': ['torque_wrench'], 'touches': ['coupling_with_plug_and_nut']}
        preds = [box('torque_wrench', WRENCH), box('coupling_with_plug_and_nut', COUPLING)]
        self.assertTrue(rule_fact(rule, preds, [(150, 120)], .25))
        far = [box('torque_wrench', WRENCH), box('coupling_with_plug_and_nut', [400, 400, 420, 420])]
        self.assertFalse(rule_fact(rule, far, [(150, 120)], .25))
        self.assertIsNone(rule_fact(rule, preds[:1], [(150, 120)], .25))

    def test_exclusive_group_keeps_larger_overlap(self):
        config = {'maxGripDistanceRatio': .25, 'debounceFrames': 1, 'rules': [
            {'label': 6, 'held': ['torque_wrench'], 'touches': ['coupling_with_plug_and_nut'], 'exclusiveGroup': 't'},
            {'label': 7, 'held': ['torque_wrench'], 'touches': ['indicator_fixture'], 'exclusiveGroup': 't'}]}
        preds = [box('torque_wrench', WRENCH), box('coupling_with_plug_and_nut', [150, 100, 220, 140]),
                 box('indicator_fixture', [195, 130, 230, 170])]
        hands = {round(k / 10, 3): {'hands': [{'landmarks': [[150 / 544, 120 / 960]] * 21}]} for k in range(6)}
        frames = [{'source_time_s': round(k / 10, 3), 'predictions': preds if 1 <= k <= 3 else
                   [box('torque_wrench', [400, 400, 500, 440])] + preds[1:]} for k in range(6)]
        labels = [e.label for e in detect(frames, hands, config, 'v', (544, 960))]
        self.assertEqual(labels, [6])

    def test_contact_from_wrench_head_decides_target(self):
        rule = {'heldAny': ['torque_wrench', 'wrench_head_indicator'], 'touchFrom': ['wrench_head_indicator'],
                'touches': ['level_indicator']}
        head = box('wrench_head_indicator', [180, 130, 210, 160])
        preds = [box('torque_wrench', WRENCH), head, box('level_indicator', [200, 150, 240, 200])]
        self.assertTrue(rule_fact(rule, preds, [(150, 120)], .05))
        # The long wrench box overlapping the indicator is not contact without the head on it.
        apart = [box('torque_wrench', [100, 100, 260, 220]), box('wrench_head_indicator', [100, 100, 120, 120]),
                 box('level_indicator', [200, 150, 240, 200])]
        self.assertFalse(rule_fact(rule, apart, [(150, 120)], .05))
        self.assertIsNone(rule_fact(rule, preds[:1] + preds[2:], [(150, 120)], .05))
        self.assertFalse(rule_fact(rule, preds, [(500, 500)], .05))

    def test_not_held_separates_cleaning_from_install(self):
        install = {'held': ['tank_o_ring'], 'notHeld': ['cleaning_pad']}
        clean = {'held': ['cleaning_pad', 'tank_o_ring']}
        preds = [box('cleaning_pad', PAD), box('tank_o_ring', RING)]
        both = [(330, 320), (410, 330)]
        self.assertFalse(rule_fact(install, preds, both, .25))
        self.assertTrue(rule_fact(clean, preds, both, .25))
        self.assertTrue(rule_fact(install, preds, [(410, 330)], .25))

    def test_detect_needs_in_and_out(self):
        config = {'maxGripDistanceRatio': .25, 'debounceFrames': 2,
                  'rules': [{'label': 9, 'held': ['air_gun']}]}
        gun = [100, 100, 200, 200]
        frames, hands = [], {}
        for k in range(8):
            t = round(k / 10, 3)
            frames.append({'source_time_s': t, 'predictions': [box('air_gun', gun)]})
            x = 150 if 2 <= k < 5 else 500
            pts = [[x / 544, 150 / 960]] * 21
            hands[t] = {'hands': [{'landmarks': pts}]}
        events = detect(frames, hands, config, 'v', (544, 960))
        self.assertEqual([(e.label, e.start_s, e.completed, e.status) for e in events], [(9, 0.2, True, 'candidate')])


if __name__ == '__main__':
    unittest.main()
