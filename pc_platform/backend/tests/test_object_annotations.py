import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app.dataset.import_object_annotations import digest, import_annotations, parse_pair


def make_pair(folder, stem, color, name='油箱', box=(10, 20, 50, 60), width=100):
    image = folder / f'{stem}.jpg'
    xml = folder / f'{stem}.xml'
    Image.new('RGB', (100, 80), color).save(image)
    xml.write_text(f'''<annotation><filename>download.jpg</filename>
<size><width>{width}</width><height>80</height></size><object><name>{name}</name>
<bndbox><xmin>{box[0]}</xmin><ymin>{box[1]}</ymin><xmax>{box[2]}</xmax><ymax>{box[3]}</ymax></bndbox>
</object></annotation>''', encoding='utf-8')
    return image, xml


class ObjectAnnotationTests(unittest.TestCase):
    def test_renamed_pair_is_matched_by_stem_and_coordinates_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            image, xml = make_pair(Path(directory), '1', 'white')
            pair = parse_pair(image, xml)
            self.assertEqual(pair['objects'][0]['bbox_xyxy'], [10, 20, 50, 60])
            self.assertEqual(pair['objects'][0]['yolo_xywh'], [.3, .5, .4, .5])
            self.assertTrue(pair['warnings'])
            self.assertIsNone(pair['objects'][0]['occluded'])

    def test_identical_xml_for_different_images_is_held_without_export(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            source.mkdir()
            make_pair(source, '1', 'white')
            make_pair(source, '2', 'black')
            output = Path(directory) / 'output'
            manifest = import_annotations(source, output)
            self.assertEqual(len(manifest['accepted']), 1)
            self.assertEqual(len(manifest['held']), 1)
            self.assertFalse((output / 'labels/2.txt').exists())

    def test_invalid_dimensions_and_boxes_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            image, xml = make_pair(folder, '1', 'white', width=120)
            with self.assertRaisesRegex(ValueError, '尺寸'):
                parse_pair(image, xml)
            image, xml = make_pair(folder, '2', 'white', box=(10, 20, 110, 60))
            with self.assertRaisesRegex(ValueError, '越界'):
                parse_pair(image, xml)

    def test_component_state_and_oring_purpose_are_kept_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            objects = []
            for index, name in enumerate(('接头+堵头', '接头+堵头+螺母', 'O型圈（油箱用）', 'O型圈（油位指示器用）')):
                image, xml = make_pair(folder, str(index), 'white', name=name)
                objects.append(parse_pair(image, xml)['objects'][0])
            self.assertEqual(len({obj['class_id'] for obj in objects}), 4)
            self.assertEqual(objects[0]['component_state'], 'plug_preassembled')
            self.assertEqual(objects[1]['component_state'], 'plug_and_nut_present')

    def test_import_preserves_sources_and_does_not_fake_train_validation_split(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'source'
            source.mkdir()
            image, xml = make_pair(source, '1', 'white')
            hashes = (digest(image), digest(xml))
            output = folder / 'output'
            manifest = import_annotations(source, output)
            self.assertEqual(hashes, (digest(image), digest(xml)))
            self.assertEqual(manifest['accepted'][0]['split'], 'unassigned')
            self.assertEqual((output / 'labels/1.txt').read_text().strip(), '0 0.30000000 0.50000000 0.40000000 0.50000000')
            with self.assertRaisesRegex(ValueError, '保留'):
                import_annotations(source, output)

    def test_ambiguous_object_is_kept_for_review_but_not_exported(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            source.mkdir()
            image, xml = make_pair(source, '3', 'white')
            text = xml.read_text(encoding='utf-8')
            second = '<object><name>酒精瓶</name><bndbox><xmin>60</xmin><ymin>10</ymin><xmax>90</xmax><ymax>70</ymax></bndbox></object>'
            xml.write_text(text.replace('</annotation>', second + '</annotation>'), encoding='utf-8')
            output = Path(directory) / 'output'
            manifest = import_annotations(source, output, {('3', 1)})
            self.assertEqual(manifest['held_object_count'], 1)
            self.assertEqual(manifest['accepted'][0]['objects'][0]['source_name'], '酒精瓶')
            self.assertEqual(manifest['accepted'][0]['held_objects'][0]['source_name'], '油箱')
            self.assertEqual((output / 'labels/3.txt').read_text().split()[0], '12')
            self.assertEqual(len((output / 'labels/3.txt').read_text().strip().splitlines()), 1)

    def test_invalid_review_object_index_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            source.mkdir()
            make_pair(source, '1', 'white')
            with self.assertRaisesRegex(ValueError, '超出'):
                import_annotations(source, Path(directory) / 'output', {('1', 2)})


if __name__ == '__main__':
    unittest.main()
