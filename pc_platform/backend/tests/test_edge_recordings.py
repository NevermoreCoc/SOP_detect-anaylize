"""从 Orin 拉录像进待标注收件箱：挑轮、对段、录像内时间窗、续传下载、去重、登记。

不连真 Orin：查询接口与文件下载都用替身，录像段是合成字节，轮记录是合成数据（source=live 只是
沿用 Orin 的字段，不是真实产线结果）。
"""
import io
import json
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path

from app.video import edge_recordings as er

BASE = 1_765_756_800.0          # 2025-12-15 00:00:00 UTC，10 的整数倍
EDGE = 'http://orin:8780'


def iso(t):
    import datetime
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec='seconds')


def cycle(cid, start, end, result):
    return {'id': cid, 'startedAt': iso(start), 'endedAt': iso(end), 'result': result, 'endReason': 'complete',
            'source': 'live'}


def frames_csv(start, count, fps):
    return 'frame,wall\n' + ''.join(f'{n},{start + n / fps:.3f}\n' for n in range(count))


class FakeOrin:
    """两段录像：BASE..BASE+300、BASE+300..BASE+600，录像帧率 2；三轮：ng 跨段、ok、review 在第一段。"""

    def __init__(self):
        self.cycles = [cycle('c1', BASE + 10, BASE + 60, 'review'), cycle('c2', BASE + 100, BASE + 150, 'ok'),
                       cycle('c3', BASE + 280, BASE + 330, 'ng')]
        self.files, self.segments = {}, []
        for n in range(2):
            name = f'station40_seg{n}'
            start = BASE + n * 300
            self.files[name + '.mkv'] = bytes([n]) * 5000
            self.files[name + '.frames.csv'] = frames_csv(start, 600, 2).encode('utf-8')
            self.segments.append({'file': name + '.mkv', 'frames': name + '.frames.csv', 'startWall': start,
                                  'endWall': start + 299.5, 'start': iso(start), 'end': iso(start + 299.5),
                                  'bytes': 5000, 'nominalFps': 2.0, 'size': [1224, 1024]})
        self.requests, self.fail_after = [], None

    def get(self, url, token=None, timeout=10):
        self.requests.append(('GET', url, token))
        if '/cycles?' in url:
            ordered = list(reversed(self.cycles))
            return {'total': len(ordered), 'cycles': ordered}
        if '/recordings?' in url:
            return {'segments': self.segments}
        raise AssertionError(url)

    def open(self, request, timeout=60):
        name = request.full_url.rsplit('/', 1)[1]
        self.requests.append(('FILE', name, request.headers.get('Range')))
        data = self.files[name]
        status = 200
        ranged = request.headers.get('Range')
        if ranged:
            data, status = data[int(ranged.split('=')[1].rstrip('-')):], 206
        if self.fail_after is not None and name.endswith('.mkv'):
            cut, self.fail_after = self.fail_after, None
            return Broken(data[:cut], status)
        return Response(data, status)


class Response(io.BytesIO):
    def __init__(self, data, status):
        super().__init__(data)
        self.status = status


class Broken(Response):
    """读完前半截就断线。"""

    def read(self, n=-1):
        data = super().read(n)
        if not data:
            raise urllib.error.URLError('连接被重置')
        return data


POLICY = {'results': ['ng', 'review'], 'okFraction': 0}


class SelectionTest(unittest.TestCase):
    def test_policy_requires_ok_fraction(self):
        with self.assertRaises(ValueError):
            er.check_policy({'results': ['ng']})
        with self.assertRaises(ValueError):
            er.check_policy({'results': ['bad'], 'okFraction': 0})
        with self.assertRaises(ValueError):
            er.check_policy({'results': [], 'okFraction': 1.5})

    def test_select_takes_listed_results_and_samples_ok_stably(self):
        cycles = [cycle(f'k{n}', BASE, BASE + 1, 'ok') for n in range(400)] + [cycle('n', BASE, BASE + 1, 'ng')]
        picked = er.select_cycles(cycles, {'results': ['ng'], 'okFraction': 0.25})
        ok = [c for c in picked if c['result'] == 'ok']
        self.assertIn('n', [c['id'] for c in picked])
        self.assertTrue(60 < len(ok) < 140)
        self.assertEqual(picked, er.select_cycles(cycles, {'results': ['ng'], 'okFraction': 0.25}))
        self.assertEqual(len(er.select_cycles(cycles, {'results': [], 'okFraction': 1})), 400)

    def test_plan_maps_cycles_to_segments(self):
        orin = FakeOrin()
        work, missing = er.plan([orin.cycles[0], orin.cycles[2], cycle('gone', BASE + 900, BASE + 950, 'ng')],
                                orin.segments, 5)
        self.assertEqual([w['segment']['file'] for w in work], ['station40_seg0.mkv', 'station40_seg1.mkv'])
        self.assertEqual([c['id'] for c, _ in work[0]['cycles']], ['c1', 'c3'])
        self.assertEqual([c['id'] for c, _ in work[1]['cycles']], ['c3'])
        self.assertEqual([c['id'] for c in missing], ['gone'])

    def test_video_window_uses_frame_index_over_nominal_fps(self):
        rows = er.read_frames(frames_csv(BASE, 600, 2) + '600,17')
        self.assertEqual(len(rows), 600)
        self.assertEqual(er.video_window(rows, 2.0, BASE + 5, BASE + 65), [5.0, 65.0])
        self.assertEqual(er.video_window(rows, 2.0, BASE + 275, BASE + 335), [275.0, 299.5])
        self.assertIsNone(er.video_window(rows, 2.0, BASE + 400, BASE + 500))


class PullTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.orin = FakeOrin()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def pull(self, **extra):
        return er.pull(EDGE, 'station40', POLICY, 5, token='t0k', root=self.root, get=self.orin.get,
                       opener=self.orin.open, **extra)

    def test_pull_downloads_needed_segments_with_cycle_windows(self):
        summary = self.pull()
        self.assertEqual(summary['pulled'], ['station40_seg0.mkv', 'station40_seg1.mkv'])
        self.assertEqual(summary['cycles'], 2)
        folder = self.root / 'station40'
        self.assertEqual((folder / 'station40_seg1.mkv').read_bytes(), bytes([1]) * 5000)
        items = er.inbox('station40', self.root)
        self.assertEqual(len(items), 2)
        first = items[0]
        self.assertEqual([c['id'] for c in first['cycles']], ['c1', 'c3'])
        self.assertEqual(first['cycles'][0]['videoWindow'], [5.0, 65.0])
        self.assertEqual(items[1]['cycles'][0]['videoWindow'], [0.0, 35.0])
        self.assertEqual(len(first['sha256']), 64)
        self.assertIsNone(first['registered'])
        self.assertTrue(all(token == 't0k' for kind, _, token in self.orin.requests if kind == 'GET'))

    def test_second_pull_skips_what_is_already_in_inbox(self):
        self.pull()
        summary = self.pull()
        self.assertEqual(summary['pulled'], [])
        self.assertEqual(len(summary['skipped']), 2)
        self.assertEqual(len(er.inbox('station40', self.root)), 2)

    def test_interrupted_download_resumes_with_range(self):
        self.orin.fail_after = 1500
        with self.assertRaises(ValueError):
            self.pull()
        part = self.root / 'station40' / 'station40_seg0.mkv.part'
        self.assertEqual(part.stat().st_size, 1500)
        self.pull()
        self.assertIn(('FILE', 'station40_seg0.mkv', 'bytes=1500-'), self.orin.requests)
        self.assertEqual((self.root / 'station40' / 'station40_seg0.mkv').read_bytes(), bytes([0]) * 5000)
        self.assertFalse(part.exists())

    def test_size_mismatch_is_rejected(self):
        self.orin.segments[0]['bytes'] = 4000
        with self.assertRaises(ValueError):
            self.pull()

    def test_time_filter_and_nothing_selected(self):
        summary = self.pull(since=BASE + 200)
        self.assertEqual(summary['cycles'], 1)
        summary = er.pull(EDGE, 'station40', {'results': [], 'okFraction': 0}, 5, root=self.root,
                          get=self.orin.get, opener=self.orin.open)
        self.assertEqual(summary, {'pulled': [], 'skipped': [], 'missing': [], 'cycles': 0})

    def test_bad_names_from_orin_are_refused(self):
        self.orin.segments[0]['file'] = '../evil.mkv'
        with self.assertRaises(ValueError):
            self.pull()

    def test_register_needs_purpose_and_records_it(self):
        self.pull()
        registry = self.root / 'video_registry.json'
        registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        with self.assertRaises(ValueError):
            er.register('station40', 'station40_seg0.mkv', None, '标注员', 'station40-camera', root=self.root,
                        registry=registry, project_root=self.root)
        entry = er.register('station40', 'station40_seg0.mkv', 'training', '标注员', 'station40-camera',
                            root=self.root, registry=registry, project_root=self.root)
        self.assertEqual(entry['purpose'], 'training')
        self.assertIn('c3(ng)', entry['note'])
        self.assertEqual(entry['path'], 'station40/station40_seg0.mkv')
        self.assertEqual(er.inbox('station40', self.root)[0]['registered']['purpose'], 'training')
        with self.assertRaises(ValueError):
            er.register('station40', 'station40_seg0.mkv', 'test', '标注员', 'station40-camera', root=self.root,
                        registry=registry, project_root=self.root)
        with self.assertRaises(KeyError):
            er.register('station40', 'nope.mkv', 'test', '标注员', 'station40-camera', root=self.root,
                        registry=registry, project_root=self.root)


if __name__ == '__main__':
    unittest.main()
