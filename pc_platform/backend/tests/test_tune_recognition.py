"""Timing-setting search against a truth timeline (fake recognition: each setting's effect is scripted)."""
import unittest

from app.training.tune_recognition import checks_of, describe, settings_grid, tune, with_settings
from app.video.truth_timeline import normalize

WINDOW = {'start_s': 0.0, 'end_s': 100.0}
RECIPE = {'id': 'r', 'cards': [{'id': 'c', 'checks': [
    {'id': 'tighten', 'recognition': {'frame': [{'held': {'anyOf': ['wrench']}}]}},
    {'id': 'dip', 'recognition': {'frame': [{'held': {'anyOf': ['pen']}}], 'voteFrames': 3}},
    {'id': 'inspect'}]}]}
TRUTH = normalize([{'check': 'tighten', 'start_s': 0, 'end_s': 20, 'target': None, 'occluded': False},
                   {'check': 'dip', 'start_s': 20, 'end_s': 40, 'target': None, 'occluded': False},
                   {'check': 'idle', 'start_s': 40, 'end_s': 100, 'target': None, 'occluded': False}])


def obs(i, check, start, end):
    return {'id': f'{check}-{i}', 'check': check, 'start_s': start, 'end_s': end, 'target': None, 'targetOptions': [],
            'status': 'candidate'}


def fake_recognize(frames, recipe, binding, trust=()):
    """tighten: fragmented (two extra completions) unless leaving needs 5 frames; dip: right only with its vote of 3."""
    c = checks_of(recipe)
    tighten = c['tighten']['recognition']
    found = [obs(1, 'tighten', 10, 19.5)] if tighten.get('exitDebounceFrames') == 5 else \
        [obs(1, 'tighten', 10, 12), obs(2, 'tighten', 13, 15), obs(3, 'tighten', 16, 19.5)]
    dip = c['dip']['recognition']
    found += [obs(1, 'dip', 30, 39.8)] if dip.get('voteFrames') == 3 else [obs(1, 'dip', 30, 39.8), obs(2, 'dip', 50, 51)]
    return found, None


class TuneTests(unittest.TestCase):
    def test_grid_and_settings(self):
        grid = list(settings_grid({'exitDebounceFrames': (None, 5), 'voteFrames': (None, 3)}))
        self.assertEqual(grid, [{}, {'voteFrames': 3}, {'exitDebounceFrames': 5}, {'exitDebounceFrames': 5, 'voteFrames': 3}])
        changed = with_settings(RECIPE, 'dip', {'holdOccludedFrames': 10})
        self.assertEqual(checks_of(changed)['dip']['recognition'], {'frame': [{'held': {'anyOf': ['pen']}}], 'holdOccludedFrames': 10},
                         'the old timing settings are replaced, the rest kept')
        self.assertEqual(describe({'exitDebounceFrames': 5, 'voteFrames': 3}), '离开 5 帧，投票 3 帧')
        self.assertEqual(describe({}), '不设')

    def test_only_settings_that_beat_the_current_ones_are_recommended(self):
        grid = {'exitDebounceFrames': (None, 5), 'voteFrames': (None, 3)}
        results, draft = tune([], RECIPE, {}, TRUTH, WINDOW, fake_recognize, grid)
        found = {r['check']: r for r in results}
        self.assertEqual([r['check'] for r in results], ['tighten', 'dip'], 'checks without recognition are skipped')
        self.assertEqual(found['tighten']['recommend'], {'exitDebounceFrames': 5})
        self.assertEqual(found['tighten']['current']['score']['f1'], 0.5)
        self.assertEqual(found['tighten']['best']['score']['f1'], 1.0)
        self.assertIsNone(found['dip']['recommend'], 'its current vote of 3 is already the best: left as it is')
        self.assertEqual(checks_of(draft)['tighten']['recognition']['exitDebounceFrames'], 5)
        self.assertEqual(checks_of(draft)['dip']['recognition']['voteFrames'], 3)


if __name__ == '__main__':
    unittest.main()
