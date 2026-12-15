"""Validate paired local VOC XML annotations and prepare detection seed data.

The user's source files are never changed. Different images with identical XML
are held for review, and samples are not assigned to train/validation splits.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

CLASSES = [
    ('tank', '油箱'), ('coupling_with_plug', '接头+堵头'),
    ('coupling_with_plug_and_nut', '接头+堵头+螺母'),
    ('tank_o_ring', 'O型圈（油箱用）'), ('nut', '螺母'),
    ('torque_wrench', '力矩扳手'), ('air_gun', '气枪'),
    ('cleaning_pad', '百洁布'), ('silicone_grease_container', '硅脂盒'),
    ('indicator_o_ring', 'O型圈（油位指示器用）'), ('level_indicator', '油位指示器'),
    ('indicator_fixture', '油位指示器工装'), ('alcohol_bottle', '酒精瓶'),
    ('red_paint_can', '红色油漆罐'), ('paint_pen', '油漆笔'),
]
CLASS_IDS = {display: index for index, (_, display) in enumerate(CLASSES)}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_pair(image_path, annotation_path):
    root = ET.parse(annotation_path).getroot()
    with Image.open(image_path) as image:
        width, height = image.size
    declared = (int(root.findtext('size/width')), int(root.findtext('size/height')))
    if declared != (width, height):
        raise ValueError(f'标注尺寸{declared}与图片尺寸{(width, height)}不同')
    objects, warnings = [], []
    if root.findtext('filename') != image_path.name:
        warnings.append('XML内文件名与实际文件名不同；按同名图片／XML配对，保留原始路径供追溯')
    for index, node in enumerate(root.findall('object'), 1):
        name = (node.findtext('name') or '').strip()
        if name not in CLASS_IDS:
            raise ValueError(f'未知类别：{name}')
        box = [float(node.findtext(f'bndbox/{key}')) for key in ('xmin', 'ymin', 'xmax', 'ymax')]
        x1, y1, x2, y2 = box
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise ValueError(f'第{index}个框越界或面积无效：{box}')
        if min(x2 - x1, y2 - y1) < 16:
            warnings.append(f'第{index}个框（{name}）较小：{x2-x1:g}×{y2-y1:g}像素；保留标注，后续需更多清晰样本')
        objects.append({'source_object_index': index, 'source_name': name, 'class_id': CLASS_IDS[name],
                        'class_name': CLASSES[CLASS_IDS[name]][0], 'bbox_xyxy': box,
                        'yolo_xywh': [(x1+x2)/2/width, (y1+y2)/2/height,
                                      (x2-x1)/width, (y2-y1)/height],
                        'occluded': None if node.findtext('occluded') is None else node.findtext('occluded') == '1',
                        'truncated': node.findtext('truncated') == '1',
                        'component_state': 'plug_preassembled' if name == '接头+堵头'
                            else ('plug_and_nut_present' if name == '接头+堵头+螺母' else None)})
    if not objects:
        raise ValueError('标注中没有零件框；不自动作为背景样本')
    return {'image': str(image_path.resolve()), 'annotation': str(annotation_path.resolve()),
            'width': width, 'height': height, 'objects': objects, 'warnings': warnings,
            'image_sha256': digest(image_path), 'annotation_sha256': digest(annotation_path)}


def render_pair(pair, path):
    original = Image.open(pair['image']).convert('RGB')
    canvas = Image.new('RGB', (original.width + 440, original.height + 80), '#f7f9fc')
    canvas.paste(original, (0, 80))
    draw = ImageDraw.Draw(canvas)
    font_path = Path('C:/Windows/Fonts/msyh.ttc')
    font = ImageFont.truetype(str(font_path), 19) if font_path.exists() else ImageFont.load_default()
    draw.text((15, 15), f"{Path(pair['image']).name} · 用户零件标注核对", fill='#17243b', font=font)
    draw.text((15, 45), '保留原始框；仅确认图片中的身份和位置', fill='#526178', font=font)
    colors = ['#ef4444', '#2563eb', '#059669', '#a855f7', '#f59e0b', '#0891b2']
    for index, obj in enumerate(pair['objects'] + pair.get('held_objects', []), 1):
        x1, y1, x2, y2 = obj['bbox_xyxy']
        color = colors[(index - 1) % len(colors)]
        draw.rectangle((x1, y1 + 80, x2, y2 + 80), outline=color, width=2)
        source_index = obj['source_object_index']
        suffix = '（待确认）' if obj.get('review_reason') else ''
        draw.text((x1, max(80, y1 + 57)), str(source_index), fill=color, font=font)
        draw.text((original.width + 20, 100 + (index - 1) * 56), f"{source_index}  {obj['source_name']}{suffix}", fill=color, font=font)
    canvas.save(path)


def import_annotations(source, output, review_holds=None):
    review_holds = set(review_holds or ())
    if output.exists() and any(output.iterdir()):
        raise ValueError('输出目录已有内容，请选择新的目录以保留之前导入的记录')
    images = {}
    for path in source.rglob('*'):
        if path.is_file() and path.suffix.lower() in ('.jpg', '.jpeg', '.png'):
            if path.stem in images:
                raise ValueError(f'同名图片不唯一：{path.stem}')
            images[path.stem] = path
    xmls = sorted(source.rglob('*.xml'))
    if not xmls:
        raise ValueError('没有找到XML标注')
    if any(stem not in {path.stem for path in xmls} or type(index) is not int or index < 1
           for stem, index in review_holds):
        raise ValueError('待确认对象必须指向已有XML和有效的1起始序号')
    accepted, held, by_annotation, counts = [], [], {}, Counter()
    output.mkdir(parents=True, exist_ok=True)
    for folder in ('images', 'labels', 'previews'):
        (output / folder).mkdir(exist_ok=True)
    for xml_path in xmls:
        image_path = images.get(xml_path.stem)
        if image_path is None:
            held.append({'annotation': str(xml_path.resolve()), 'reason': '没有同名图片'})
            continue
        try:
            pair = parse_pair(image_path, xml_path)
        except (ValueError, TypeError, ET.ParseError, OSError) as error:
            held.append({'image': str(image_path.resolve()), 'annotation': str(xml_path.resolve()), 'reason': str(error)})
            continue
        hold_indices = {index for stem, index in review_holds if stem == xml_path.stem}
        if any(index > len(pair['objects']) for index in hold_indices):
            raise ValueError('待确认对象序号超出标注数量')
        pair['held_objects'] = [{**obj, 'review_reason': '类别与框范围的语义待用户确认；本框不导出为训练标签'}
                                for obj in pair['objects'] if obj['source_object_index'] in hold_indices]
        pair['objects'] = [obj for obj in pair['objects'] if obj['source_object_index'] not in hold_indices]
        if not pair['objects']:
            held.append({**pair, 'reason': '全部对象均待确认'})
            continue
        prior = by_annotation.get(pair['annotation_sha256'])
        if prior and prior['image_sha256'] != pair['image_sha256']:
            held.append({**pair, 'reason': f"标注与{Path(prior['annotation']).name}完全相同，但图片不同；需重新导出对应标注"})
            continue
        by_annotation[pair['annotation_sha256']] = pair
        pair['split'] = 'unassigned'
        accepted.append(pair)
        shutil.copyfile(image_path, output / 'images' / image_path.name)
        lines = []
        for obj in pair['objects']:
            counts[obj['source_name']] += 1
            lines.append(str(obj['class_id']) + ' ' + ' '.join(f'{value:.8f}' for value in obj['yolo_xywh']))
        (output / 'labels' / f'{image_path.stem}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        render_pair(pair, output / 'previews' / f'{image_path.stem}.png')
    manifest = {'source': str(source.resolve()), 'format': 'VOC pixel boxes → YOLO normalized xywh',
                'coordinate_note': '保留XML像素边界值，不自动平移坐标或改动原始标注',
                'classes': [{'id': index, 'name': name, 'display_name': display} for index, (name, display) in enumerate(CLASSES)],
                'accepted': accepted, 'held': held, 'counts': dict(counts),
                'held_object_count': sum(len(pair.get('held_objects', [])) for pair in accepted),
                'training_note': '这是身份确认种子数据，尚未拆分训练／验证，也未启动模型训练；两种用途O型圈及预装组件状态保留独立类别'}
    scope_path = source / 'annotation_scope.json'
    if scope_path.exists():
        scope = json.loads(scope_path.read_text(encoding='utf-8'))
        manifest.update(annotation_scope=scope['annotation_scope'],
                        completeness=scope['completeness'],
                        training_eligible_alone=scope['training_eligible_alone'],
                        annotation_scope_sha256=digest(scope_path))
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    report = ['# 用户零件标注接收结果', '',
              f'有效图片：{len(accepted)}；有效框：{sum(counts.values())}；待修正组：{len(held)}；待确认单框：{manifest["held_object_count"]}。', '',
              '## 已接收', '', '| 图片 | 框数 | 核对图 |', '|---|---:|---|']
    for pair in accepted:
        stem = Path(pair['image']).stem
        report.append(f"| {Path(pair['image']).name} | {len(pair['objects'])} | [查看](previews/{stem}.png) |")
    report += ['', '## 类别与数量', '', '| 类别 | 有效框数 |', '|---|---:|']
    report += [f'| {name} | {count} |' for name, count in counts.items()]
    report += ['', '## 待修正', '']
    for pair in held:
        report.append(f"- {Path(pair['annotation']).name}：{pair['reason']}。本组未输出到训练种子图片和标签中。")
    for pair in accepted:
        for obj in pair.get('held_objects', []):
            report.append(f"- {Path(pair['annotation']).name}第{obj['source_object_index']}个对象“{obj['source_name']}”：{obj['review_reason']}。原框保留在核对图和清单中。")
    if not held and not manifest['held_object_count']:
        report.append('- 无。')
    report += ['', '## 保留的信息与限制', '',
               '- 导入过程未改动源图片和XML；XML中的download.jpg不会被用作实际文件定位。',
               '- 接头＋堵头与接头＋堵头＋螺母保留为不同装配状态；油箱用O型圈与指示器用O型圈分开记录。',
               (f"- 酒精瓶已接收{counts['酒精瓶']}个框，可用于后续扩标；单个框不足以验证该类别的识别效果。" if counts['酒精瓶']
                else '- 酒精瓶已加入目标类别，但当前有效标注没有酒精瓶框，尚不能由此训练该类别。'),
               '- 图片中的零件身份不等于视频里的工步完成，也不能直接确定接头A/B的持续身份。',
               '- 输出仅用于后续扩充标注；不把同一轮的几张截图分别当作独立训练和验证视频。']
    (output / 'report.md').write_text('\n'.join(report) + '\n', encoding='utf-8')
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--hold-object', action='append', default=[], help='暂缓某框：图片同名编号:XML中从1起始的对象序号，例如3:1')
    args = parser.parse_args()
    holds = {(value.rsplit(':', 1)[0], int(value.rsplit(':', 1)[1])) for value in args.hold_object}
    manifest = import_annotations(args.source, args.output, holds)
    print(json.dumps({'accepted_images': len(manifest['accepted']),
                      'accepted_boxes': sum(manifest['counts'].values()), 'held_pairs': len(manifest['held']),
                      'held_objects': manifest['held_object_count']}))
