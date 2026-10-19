"""Label events → observations through the shared adapter (platform and demo use the same code)."""
import json
import unittest

from evidence_adapter import ADAPTERS, adapter_errors, event_observation, load_adapter, observation_from_dict
from project_config import ROOT
from sop_analysis import Event

BINDING = {'roles': {'couplings': ['coupling_A', 'coupling_B'], 'indicator': ['indicator']}}
ADAPTER = {'evidenceLevel': 'as_reported', 'idleLabels': [0], 'labels': {
    '6': {'action': 'fastener.tighten', 'subject': 'fastener', 'targetRole': 'couplings'},
    '7': {'action': 'fastener.tighten', 'subject': 'fastener', 'targetRole': 'indicator'}}}


class EvidenceAdapterTests(unittest.TestCase):
    def test_role_becomes_target_options_only_without_explicit_target(self):
        o = event_observation(Event('v', 1, 2, 6, status='rule'), ADAPTER, BINDING, 'src', 'p', 'e1')
        self.assertEqual(o['targetOptions'], ['coupling_A', 'coupling_B'])
        self.assertTrue(o['trusted'])
        o = event_observation(Event('v', 1, 2, 6, status='rule', target_id='coupling_B'), ADAPTER, BINDING, 'src', 'p',
                              'e2')
        self.assertEqual((o['target'], o['targetOptions']), ('coupling_B', []))
        self.assertEqual(observation_from_dict(o).target_options, ())

    def test_trust_policy(self):
        self.assertFalse(event_observation(Event('v', 1, 2, 7, status='candidate'), ADAPTER, BINDING, 's', 'p', 'a')
                         ['trusted'])
        candidate = {**ADAPTER, 'evidenceLevel': 'candidate'}
        self.assertFalse(event_observation(Event('v', 1, 2, 7, status='rule'), candidate, BINDING, 's', 'p', 'b')
                         ['trusted'])
        # An explicit choice (a development demo) overrides the default.
        self.assertTrue(event_observation(Event('v', 1, 2, 7, status='candidate'), ADAPTER, BINDING, 's', 'p', 'c',
                                          trusted=True)['trusted'])

    def test_unmapped_label_has_no_action(self):
        o = event_observation(Event('v', 1, 2, 99, status='rule'), ADAPTER, BINDING, 's', 'p', 'x')
        self.assertIsNone(o['action'])

    def test_shipped_adapters_match_the_oil_tank_recipe(self):
        recipe = json.loads((ROOT / 'prototype_sop/recipes/oil-tank.json').read_text(encoding='utf-8'))
        binding = json.loads((ROOT / 'prototype_sop/bindings/oil-tank-station40.json').read_text(encoding='utf-8'))
        for name in ('oil_tank_labels.v1.json', 'paint_step6_lstm.v1.json'):
            self.assertEqual(adapter_errors(load_adapter(ADAPTERS / name), recipe, binding), [])
        self.assertEqual(adapter_errors({'labels': {'1': {'targetRole': 'nowhere'}}}, recipe, binding),
                         ['适配器标签 1 的目标角色 nowhere 不在工艺中'])


if __name__ == '__main__':
    unittest.main()
