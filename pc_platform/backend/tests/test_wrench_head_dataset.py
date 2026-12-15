"""Wrench-head dataset import on synthetic files."""
import csv
import hashlib
import tempfile
import unittest
from pathlib import Path

from app.dataset.build_wrench_head_dataset import build, read_yolo


def make_source(folder, labels):
    (folder / '图片').mkdir(parents=True)
    (folder / '标注').mkdir()
    rows = [['image', 'time_s', 'reason', 'sha256']]
    for k, (name, text) in enumerate(labels.items()):
        data = name.encode()
        (folder / '图片' / name).write_bytes(data)
        rows.append([name, f'{300 + k}.00', 'x', hashlib.sha256(data).hexdigest()])
        if text is not None:
            (folder / '标注' / f'{Path(name).stem}.txt').write_text(text, encoding='utf-8')
    with (folder / 'selection.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        csv.writer(handle).writerows(rows)


class WrenchHeadDatasetTests(unittest.TestCase):
    def test_read_yolo_validates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.txt'
            path.write_text('0 0.5 0.5 0.1 0.1\n1 0.2 0.2 0.1 0.1', encoding='utf-8')
            self.assertEqual(len(read_yolo(path, 2)), 2)
            path.write_text('2 0.5 0.5 0.1 0.1', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '超出范围'):
                read_yolo(path, 2)
            path.write_text('0 0.98 0.5 0.1 0.1', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '越界'):
                read_yolo(path, 2)

    def test_partial_background_unknown_and_split(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            make_source(folder / 'src', {'a.jpg': '1 0.5 0.5 0.1 0.1', 'b.jpg': None, 'c.jpg': '2 0.5 0.5 0.1 0.1',
                                         'd.jpg': '0 0.5 0.5 0.1 0.1\n1 0.2 0.2 0.1 0.1'})
            names = ['wrench_head_coupling', 'wrench_head_indicator', 'wrench_head_unknown']
            manifest = build(folder / 'src', folder / 'out', names, [(303, 400)])
            self.assertEqual(manifest['counts']['excluded_unknown'], ['c.jpg'])
            self.assertEqual(manifest['counts']['background_images'], 1)
            self.assertEqual(manifest['counts']['boxes'], {'wrench_head_coupling': 1, 'wrench_head_indicator': 2})
            self.assertEqual([r['split'] for r in manifest['images']], ['train', 'train', 'val'])
            self.assertEqual((folder / 'out/labels/train/b.txt').read_text(encoding='utf-8'), '')


if __name__ == '__main__':
    unittest.main()
