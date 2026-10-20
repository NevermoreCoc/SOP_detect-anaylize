"""Platform prototype contracts on the shared kernel (synthetic fixtures and saved review files; not model accuracy)."""
import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path

from prototype_sop import platform_api as api
from sop_analysis import Event, analyze_cycle, load_config

ROOT = Path(__file__).resolve().parents[1]
PROTO = ROOT / 'prototype_sop'


def load(kind, name):
    return json.loads((PROTO / kind / name).read_text(encoding='utf-8'))


SCENES = {'oil-tank': (load('recipes', 'oil-tank/v4.json'), load('bindings', 'oil-tank-station40-reference/v3.json')),
          'cover': (load('recipes', 'cover/v2.json'), load('bindings', 'cover-demo-station/v1.json'))}


def judge(recipe, binding, stream, closed=True):
    return api.evaluate_run(recipe, binding, {**stream['run'], 'closed': closed}, stream['observations'])


class PlatformContractTests(unittest.TestCase):
    def test_shared_kernel_cases_for_both_recipes(self):
        for name, (recipe, binding) in SCENES.items():
            with self.subTest(name):
                self.assertEqual(api.validate(recipe, binding), [])
                self.assertEqual(judge(recipe, binding, api.simulate(recipe, binding))['status'], 'PASS')
                for case, status in (('repeat', 'FAIL'), ('missing', 'FAIL'), ('early', 'FAIL'),
                                     ('unknown', 'INDETERMINATE')):
                    self.assertEqual(judge(recipe, binding, api.simulate(recipe, binding, case))['status'], status, case)
                rework = judge(recipe, binding, api.simulate(recipe, binding, 'rework'))
                self.assertEqual(rework['status'], 'PASS')
                self.assertEqual(len(rework['rework']), 1)

    def test_card_layout_does_not_rewrite_dependencies(self):
        recipe, binding = copy.deepcopy(SCENES['oil-tank'])
        stream = api.simulate(recipe, binding)
        recipe['cards'].reverse()
        self.assertEqual(judge(recipe, binding, stream)['status'], 'PASS')

    def test_same_lap_from_two_sources_cannot_become_second_circle(self):
        recipe, binding = SCENES['oil-tank']
        stream = api.simulate(recipe, binding)
        lap = next(o for o in stream['observations'] if o['action'] == 'inspect.orbit')
        lap['units'] = 1
        stream['observations'].append({**lap, 'id': 'model-copy', 'provider': '模型'})
        result = judge(recipe, binding, stream)
        inspect = result['cards'][0]['checks'][0]
        self.assertEqual((inspect['status'], inspect['units']), ('partial', 1))
        self.assertIn('duplicate', [e['decision'] for e in result['log']])

    def test_tightening_one_position_before_installing_the_other(self):
        recipe, binding = SCENES['oil-tank']
        stream = api.simulate(recipe, binding)
        obs = stream['observations']
        install_a = next(o for o in obs if o.get('subject') == 'coupling_assembly' and o['target'] == 'coupling_A')
        install_b = next(o for o in obs if o.get('subject') == 'coupling_assembly' and o['target'] == 'coupling_B')
        tighten_a = next(o for o in obs if o['action'] == 'fastener.tighten' and o['target'] == 'coupling_A')
        # The vacated slot stays observed as idle, so nothing becomes unknown.
        obs.append({'id': 'vacated', 'source': tighten_a['source'], 'start_s': tighten_a['start_s'],
                    'end_s': tighten_a['end_s'], 'action': None, 'idle': True})
        tighten_a.update(start_s=install_a['end_s'] + .1, end_s=install_a['end_s'] + .3)
        self.assertLess(tighten_a['end_s'], install_b['start_s'])
        self.assertEqual(judge(recipe, binding, stream)['status'], 'PASS')

    def test_evidence_from_another_source_or_cycle_cannot_fill_cards(self):
        recipe, binding = SCENES['cover']
        stream = api.simulate(recipe, binding)
        actions = [o for o in stream['observations'] if o['action']]
        actions[0]['source'] = 'other-station'
        actions[1].update(start_s=actions[1]['start_s'] + 1000, end_s=actions[1]['end_s'] + 1000)
        result = judge(recipe, binding, stream)
        self.assertNotEqual(result['status'], 'PASS')
        self.assertEqual({e['decision'] for e in result['log'] if e['id'] in (actions[0]['id'], actions[1]['id'])},
                         {'rejected', 'outside'})

    def test_run_keeps_its_snapshot_while_draft_changes(self):
        recipe, binding = copy.deepcopy(SCENES['cover'])
        stream = api.simulate(recipe, binding)
        snapshot = copy.deepcopy(recipe)
        recipe['version'] += 1
        recipe['cards'][0]['checks'][0]['requirement'] = {'type': 'count', 'count': 3}
        result = judge(snapshot, binding, stream)
        self.assertEqual((result['status'], result['snapshot']['recipeVersion']), ('PASS', snapshot['version']))

    def test_required_torque_needs_manual_or_device_confirmation(self):
        recipe, binding = SCENES['cover']
        stream = api.simulate(recipe, binding)
        for o in stream['observations']:
            o.pop('measurement', None)
        self.assertNotEqual(judge(recipe, binding, stream)['status'], 'PASS')

    def test_dependency_cycle_and_unbound_role_rejected(self):
        recipe, binding = copy.deepcopy(SCENES['cover'])
        recipe['cards'][0]['checks'][0]['requires'] = [{'from': ['mark-bolts'], 'scope': 'all'}]
        self.assertIn('前置条件存在环路', api.validate(recipe, binding))
        recipe, binding = copy.deepcopy(SCENES['cover'])
        del binding['roles']['fasteners']
        self.assertTrue(any('未在工位绑定中' in e for e in api.validate(recipe, binding)))

    def test_binding_is_separate_from_recipe(self):
        recipe, binding = copy.deepcopy(SCENES['cover'])
        binding['roles']['fasteners'] = ['bolt_A', 'bolt_B', 'bolt_C', 'bolt_D']
        binding['id'] = 'cover-four-bolt-station'
        result = judge(recipe, binding, api.simulate(recipe, binding))
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['cards'][2]['checks'][0]['targets'][-1], 'bolt_D')

    def test_two_instances_of_one_atom_stay_independent(self):
        recipe, binding = SCENES['cover']
        self.assertEqual(sum(c['atom'] == 'assemble.install' for card in recipe['cards'] for c in card['checks']), 2)
        self.assertEqual(judge(recipe, binding, api.simulate(recipe, binding))['status'], 'PASS')


class SavedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.recipe, self.binding = SCENES['oil-tank']

    def test_lstm_candidates_never_complete_any_card(self):
        stream = api.reference(self.binding, 'lstm_candidate')
        self.assertEqual(stream['adapter']['evidenceLevel'], 'candidate')
        result = judge(self.recipe, self.binding, stream)
        self.assertEqual(result['status'], 'INDETERMINATE')
        self.assertEqual([c['status'] for c in result['cards'] if c['status'] == 'complete'], [])

    def test_manual_marks_keep_missing_tightening_as_unobserved(self):
        result = judge(self.recipe, self.binding, api.reference(self.binding, 'manual_reference'))
        mark = next(c for c in result['cards'] if c['id'] == 'mark')
        checks = {c['id']: c for c in mark['checks']}
        self.assertEqual(checks['dip']['status'], 'complete')
        self.assertNotEqual(checks['mark-couplings']['status'], 'complete')
        # The indicator mark is manual-confirmation only (user decision 2026-10-16).
        self.assertNotEqual(checks['mark-indicator']['status'], 'complete')
        # Earlier steps lie outside this 310–355 s window: unobserved, never "missing".
        self.assertEqual(result['cards'][0]['status'], 'unknown')
        self.assertEqual(result['status'], 'INDETERMINATE')

    def test_blank_csv_confidence_becomes_null(self):
        stream = api.reference(self.binding, 'manual_reference')
        self.assertTrue(all(o['confidence'] is None for o in stream['observations']))

    def test_additional_dips_are_extra_not_duplicates(self):
        result = judge(self.recipe, self.binding, api.reference(self.binding, 'manual_reference'))
        dips = [e['decision'] for e in result['log'] if e['action'] == 'tool.dip']
        self.assertEqual((dips.count('accepted'), dips.count('extra'), dips.count('duplicate')), (1, 2, 0))

    def test_oil_tank_recording_cannot_be_judged_as_cover(self):
        recipe, binding = SCENES['cover']
        stream = api.reference(binding, 'manual_reference')
        self.assertTrue(stream['run']['source'].startswith('unbound:'))
        with self.assertRaisesRegex(ValueError, '不属于该工位'):
            judge(recipe, binding, stream)
        stream['run']['source'] = binding['sources'][0]['id']
        result = judge(recipe, binding, stream)
        self.assertTrue(all(e['decision'] == 'rejected' for e in result['log']))


class EvidenceSourcePolicyTests(unittest.TestCase):
    def setUp(self):
        self.recipe, self.binding = SCENES['oil-tank']

    def run_with_indicator_status(self, status):
        stream = api.simulate(self.recipe, self.binding)
        for o in stream['observations']:
            if o['action'] == 'surface.mark' and o['target'] == 'indicator':
                o['status'] = status
        return judge(self.recipe, self.binding, stream)

    def test_vision_rule_cannot_confirm_indicator_mark(self):
        result = self.run_with_indicator_status('rule')
        mark = next(c for c in next(c for c in result['cards'] if c['id'] == 'mark')['checks'] if c['id'] == 'mark-indicator')
        self.assertEqual(mark['status'], 'review')
        self.assertTrue(any('manual' in r for r in mark['reasons']))
        self.assertEqual(result['status'], 'INDETERMINATE')

    def test_manual_confirmation_completes_indicator_mark(self):
        self.assertEqual(self.run_with_indicator_status('manual')['status'], 'PASS')

    def test_legacy_config_applies_same_policy(self):
        config = load_config(ROOT / 'config/sop.json')
        order = [(1, None), (2, 'coupling_A'), (2, 'coupling_B'), (4, 'coupling_A'), (4, 'coupling_B'), (5, 'indicator'),
                 (6, 'coupling_A'), (6, 'coupling_B'), (7, 'indicator'), (13, None), (8, None), (9, None), (10, None),
                 (14, None), (11, 'coupling_A'), (11, 'coupling_B'), (12, 'indicator')]
        events = [Event('v', i, i + 1, label, status='rule' if label == 12 else 'manual', target_id=target,
                        completed_units=2 if label == 1 else (1 if label == 14 else None), completed=True)
                  for i, (label, target) in enumerate(order)]
        self.assertEqual(analyze_cycle(events, config, 'v', 0, len(order))['status'], 'INDETERMINATE')
        events[-1] = replace(events[-1], status='manual')
        self.assertEqual(analyze_cycle(events, config, 'v', 0, len(order))['status'], 'PASS')


class LegacyParityTests(unittest.TestCase):
    """config/sop.json (label based) and the v2 recipe must give the same verdicts."""

    def setUp(self):
        self.config = load_config(ROOT / 'config/sop.json')
        self.recipe, self.binding = SCENES['oil-tank']
        self.labels = json.loads((ROOT / 'config/adapters/oil_tank_labels.v1.json').read_text(encoding='utf-8'))
        order = [(1, None), (2, 'coupling_A'), (4, 'coupling_A'), (6, 'coupling_A'), (14, None), (11, 'coupling_A'),
                 (5, 'indicator'), (7, 'indicator'), (12, 'indicator'), (2, 'coupling_B'), (4, 'coupling_B'),
                 (6, 'coupling_B'), (11, 'coupling_B'), (13, None), (8, None), (9, None), (10, None)]
        self.events = [Event('v', i, i + 1, label, status='manual', target_id=target,
                             completed_units=2 if label == 1 else (1 if label == 14 else None), completed=True)
                       for i, (label, target) in enumerate(order)]

    def to_observations(self, events):
        source = self.binding['sources'][0]['id']
        out = []
        for i, e in enumerate(events):
            mapped = self.labels['labels'].get(str(e.label))
            out.append({'id': str(i), 'source': source, 'start_s': e.start_s, 'end_s': e.end_s,
                        'action': mapped['action'] if mapped else None, 'subject': mapped['subject'] if mapped else None,
                        'target': e.target_id, 'idle': e.label in self.labels['idleLabels'],
                        'completed': e.completed, 'units': e.completed_units})
        return out

    def scenarios(self):
        e = self.events
        dip = next(i for i, x in enumerate(e) if x.label == 14)
        swapped = list(e)
        swapped[dip], swapped[dip + 1] = (replace(e[dip + 1], start_s=e[dip].start_s, end_s=e[dip].end_s),
                                          replace(e[dip], start_s=e[dip + 1].start_s, end_s=e[dip + 1].end_s))
        early = replace(next(x for x in e if x.label == 11), start_s=1.5, end_s=1.8)
        yield 'normal', e
        yield 'rotated', [replace(x, start_s=i, end_s=i + 1) for i, x in enumerate(e[-4:] + e[:-4])]
        yield 'mark_rework', sorted(e + [early], key=lambda x: x.start_s)
        yield 'dip_after_mark', swapped
        yield 'no_dip', [replace(x, label=0, completed=None, completed_units=None) if x.label == 14 else x for x in e]
        yield 'same_mark_twice', [replace(x, target_id='coupling_A') if x.label == 11 else x for x in e]
        yield 'no_counts', [replace(x, completed_units=None) for x in e]
        yield 'no_targets', [replace(x, target_id=None) for x in e]
        yield 'bare_coupling', [replace(x, completed=False) if x.label == 2 else x for x in e]
        yield 'gaps', [replace(x, start_s=x.start_s + .1) for x in e]

    def test_same_verdicts(self):
        end = len(self.events)
        for name, events in self.scenarios():
            with self.subTest(name):
                legacy = analyze_cycle(events, self.config, 'v', 0, end)
                run = {'source': self.binding['sources'][0]['id'], 'start_s': 0, 'end_s': end, 'closed': True}
                v2 = api.evaluate_run(self.recipe, self.binding, run, self.to_observations(events))
                self.assertEqual(v2['status'], legacy['status'])
                done = all(c['status'] == 'complete' for card in v2['cards'] for c in card['checks'])
                self.assertEqual(done, legacy['all_required_completed'])


if __name__ == '__main__':
    unittest.main()
