"""试跑配置生成：草稿拼出来的配置要能通过工位端校验，且不带识别不了的检查项。"""
import json
import tempfile
import unittest
from pathlib import Path

from edge.station import stations
from edge.tools.prepare_trial import DRAFTS, file_sha, trial_documents, write_configs


def draft(name):
    return json.loads((DRAFTS / name).read_text(encoding='utf-8'))


class PrepareTrialTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.files = []
        for name in ('w.pt', 'v.mp4'):
            path = self.root / name
            path.write_bytes(name.encode())
            self.files.append((path, file_sha(path)))
        self.documents = trial_documents(draft('recipe.draft.json'), draft('binding.draft.json'),
                                         draft('tool_actions.dev.json'), *self.files)

    def test_written_configs_pass_station_validation(self):
        recipe, binding, station, _ = self.documents
        edge, board = write_configs(self.root / 'out', recipe, binding, station)
        self.assertEqual(stations.errors(stations.load('station40', edge), edge), [])
        self.assertTrue((board / 'stations/station40.json').is_file())
        self.assertEqual(stations.published(station, edge)[0]['id'], 'oil-tank-batch')

    def test_unrecognised_checks_are_listed_not_judged(self):
        recipe, _, _, skipped = self.documents
        judged = [c['id'] for card in recipe['cards'] for c in card['checks']]
        self.assertEqual(judged, ['pretighten-couplings', 'tighten-couplings', 'tighten-nuts', 'tighten-indicators', 'mark'])
        self.assertEqual(sorted(skipped), ['install-couplings', 'install-indicators', 'install-nuts'])


if __name__ == '__main__':
    unittest.main()
