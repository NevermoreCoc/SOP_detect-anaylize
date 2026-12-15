"""Build a small, manually reviewed expansion without accepting model pseudo-labels."""
import argparse
from collections import Counter
import copy
import json
from pathlib import Path
import shutil

from PIL import Image

from app.training.train_detector_trial import sha256

ROOT = Path(__file__).resolve().parent.parent.parent

# Boxes were reviewed against the decoded source frames and the user's examples.
# Coordinates refer to the source frame, before an optional crop.
TRAIN_ADDITIONS = [
    {'time': 224, 'name': 'reviewed_224.jpg', 'crop': None,
     'objects': [(0, [140, 233, 410, 430]), (5, [402, 90, 493, 335]),
                 (6, [178, 0, 264, 136]), (7, [27, 170, 166, 229]),
                 (8, [155, 115, 191, 154]), (11, [392, 158, 441, 205]),
                 (4, [0, 321, 16, 342]), (4, [10, 312, 29, 332]),
                 (9, [41, 313, 80, 339])],
     'note': '竖直扳手；油箱受手遮挡。被手完全遮住的接头不推断组件状态。'},
    {'time': 160, 'name': 'reviewed_bottle_160.jpg', 'crop': [300, 0, 435, 152],
     'objects': [(12, [321, 0, 430, 152])],
     'note': '倒置酒精瓶局部；瓶体与瓶盖为检测对象，细长滴液管不纳入瓶体框。'},
    {'time': 276, 'name': 'reviewed_airgun_276.jpg', 'crop': [80, 0, 335, 300],
     'objects': [(6, [80, 0, 308, 297]), (12, [275, 20, 321, 178]),
                 (5, [80, 250, 206, 300])],
     'note': '手持气枪及软管；保留裁剪边缘可见的扳手标签，避免当成背景。'},
    {'time': 318, 'name': 'reviewed_negative_hat_318.jpg', 'crop': [335, 0, 544, 100],
     'objects': [], 'note': '帽子背景负样本，裁剪内无当前13类对象；空标签是刻意保留。'},
]

ADDITIONAL_POSES = [
    {'time': 252, 'name': 'reviewed_252.jpg', 'crop': None,
     'objects': [(0, [38, 328, 319, 541]), (5, [174, 69, 314, 357]),
                 (6, [0, 0, 86, 218]), (8, [0, 204, 35, 252]),
                 (11, [275, 219, 306, 263]), (2, [121, 509, 151, 540])],
     'note': '另一角度手持扳手；前侧接头组件仅部分可见，不作为装配完成证据。'},
    {'time': 174, 'name': 'reviewed_edge_bottle_174.jpg', 'crop': [0, 340, 118, 607],
     'objects': [(12, [0, 340, 109, 585])],
     'note': '画面左边缘的截断酒精瓶局部，保留截断姿态用于试验。'},
]

# Class-scoped diagnostics: other classes in each full frame are NOT labelled.
# They are never used as full-frame training labels or scored as false positives.
DIAGNOSTICS = [
    {'time': 248, 'scope': [5], 'objects': [(5, [268, 34, 318, 362])],
     'note': '仅评估力矩扳手：竖直、握持遮挡。'},
    {'time': 334, 'scope': [0], 'objects': [(0, [119, 236, 404, 412])],
     'note': '仅评估油箱：真实油箱与帽子同时出现，用于检查帽子误检。'},
    {'time': 186, 'scope': [12], 'objects': [(12, [0, 392, 77, 657])],
     'note': '仅评估酒精瓶：画面左边缘的局部瓶体，遮挡及截断。'},
]


def render_annotations(path, objects, classes, output):
    from PIL import ImageDraw, ImageFont
    original = Image.open(path).convert('RGB')
    canvas = Image.new('RGB', (max(original.width, 700), original.height + 130 + len(objects)*26), '#f7f9fc')
    canvas.paste(original, (0, 100))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 17)
    draw.text((12, 10), '新增训练参考标注 · 助手逐图核对', fill='#17243b', font=font)
    draw.text((12, 38), '不是模型预测；原用户标注保留不变', fill='#50617b', font=font)
    for index, obj in enumerate(objects, 1):
        x1, y1, x2, y2 = obj['bbox_xyxy']
        draw.rectangle((x1, y1+100, x2, y2+100), outline='#ef4444', width=2)
        draw.text((x1, max(100, y1+80)), str(index), fill='#ef4444', font=font)
        draw.text((12, original.height+112+(index-1)*26),
                  f'{index} {classes[obj["class_id"]]["display_name"]}', fill='#17243b', font=font)
    if not objects:
        draw.text((12, original.height+112), '背景负样本：当前13类对象均未出现', fill='#17243b', font=font)
    canvas.save(output)


def objects_for_crop(items, crop, width, height, classes):
    left, top = crop[:2] if crop else (0, 0)
    objects = []
    for class_id, coordinates in items:
        x1, y1, x2, y2 = coordinates
        box = [x1-left, y1-top, x2-left, y2-top]
        a, b, c, d = box
        if not (0 <= a < c <= width and 0 <= b < d <= height):
            raise ValueError(f'人工标注框超出图片边界：{box}')
        objects.append({'class_id': class_id, 'class_name': classes[class_id]['name'],
                        'source_name': classes[class_id]['display_name'], 'bbox_xyxy': box,
                        'yolo_xywh': [(a+c)/2/width, (b+d)/2/height, (c-a)/width, (d-b)/height],
                        'annotation_origin': 'assistant_manual_visual_review',
                        'component_state': None})
    return objects


def build(seed, frames, output, additional_poses=False, preserve_scale=False):
    if output.exists():
        raise ValueError('输出目录已存在；请保留旧数据并使用新目录')
    manifest = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))
    classes = manifest['classes']
    output.mkdir(parents=True)
    for directory in ('images', 'labels', 'previews'):
        (output / directory).mkdir()
    accepted = []
    for original in manifest['accepted']:
        pair = copy.deepcopy(original)
        name = Path(pair['image']).name
        for directory, suffix in (('images', Path(name).suffix), ('labels', '.txt')):
            file = name if directory == 'images' else Path(name).stem + suffix
            shutil.copyfile(seed / directory / file, output / directory / file)
        pair['image'] = str((output / 'images' / name).resolve())
        pair['annotation_origin'] = 'user_voc_seed'
        pair['source_frame_sha256'] = pair['image_sha256']
        accepted.append(pair)
    additions = TRAIN_ADDITIONS + (ADDITIONAL_POSES if additional_poses else [])
    for entry in additions:
        source = frames / f'frame_{entry["time"]:07.2f}.jpg'
        original = Image.open(source).convert('RGB')
        image = original.crop(entry['crop']) if entry['crop'] else original
        if entry['crop'] and preserve_scale:
            canvas = Image.new('RGB', original.size, '#727272')
            canvas.paste(image, tuple(entry['crop'][:2]))
            image = canvas
        path = output / 'images' / entry['name']
        if entry['crop']:
            image.save(path, quality=95)
        else:
            shutil.copyfile(source, path)
        coordinate_crop = None if preserve_scale else entry['crop']
        objects = objects_for_crop(entry['objects'], coordinate_crop, *image.size, classes)
        label = output / 'labels' / (path.stem + '.txt')
        label.write_text(''.join(str(obj['class_id']) + ' ' +
                         ' '.join(f'{v:.10f}' for v in obj['yolo_xywh']) + '\n' for obj in objects),
                         encoding='utf-8')
        pair = {'image': str(path.resolve()), 'image_sha256': sha256(path),
                'width': image.width, 'height': image.height, 'objects': objects,
                'annotation_origin': 'assistant_manual_visual_review', 'source_frame': str(source.resolve()),
                'source_frame_sha256': sha256(source), 'source_time_seconds': entry['time'],
                'crop_xyxy': entry['crop'], 'preserve_original_scale': bool(preserve_scale and entry['crop']),
                'note': entry['note'], 'held_objects': []}
        accepted.append(pair)
        render_annotations(path, objects, classes, output / 'previews' / (path.stem + '.png'))
    counts = Counter(obj['source_name'] for pair in accepted for obj in pair['objects'])
    expanded = {'source': str(seed.resolve()), 'classes': classes, 'accepted': accepted,
                'held': [], 'held_object_count': 0, 'counts': dict(counts),
                'parent_manifest_sha256': sha256(seed / 'manifest.json'),
                'annotation_policy': '原用户标注不变；新增框由助手逐图核对，未使用模型预测作为真值。',
                'training_note': '同一录像的少量扩充数据；含局部裁剪、截断物体及1张无目标负样本。',
                'crop_policy': '保留原图尺寸及位置，未标注区域遮为灰色' if preserve_scale else '裁剪区域作为独立图片'}
    (output / 'manifest.json').write_text(json.dumps(expanded, ensure_ascii=False, indent=2), encoding='utf-8')
    diagnostic_entries = []
    train_sources = {pair['source_frame_sha256'] for pair in accepted}
    for entry in DIAGNOSTICS:
        source = frames / f'frame_{entry["time"]:07.2f}.jpg'
        if sha256(source) in train_sources:
            raise ValueError('诊断帧已进入训练来源，停止构建')
        image = Image.open(source)
        objects = objects_for_crop(entry['objects'], None, *image.size, classes)
        diagnostic_entries.append({'image': str(source.resolve()), 'image_sha256': sha256(source),
                                   'source_time_seconds': entry['time'], 'class_scope': entry['scope'],
                                   'objects': objects, 'note': entry['note']})
    diagnostic = {'role': 'same_recording_class_scoped_diagnostic', 'independent_test': False,
                  'selection_note': '针对第一轮已发现的问题挑选；同录像且部分时间邻近，不能据此估计泛化准确率。',
                  'annotation_origin': 'assistant_manual_visual_review', 'classes': classes,
                  'images': diagnostic_entries}
    (output / 'diagnostics.json').write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 零件识别扩充数据', '',
             f'共{len(accepted)}张训练图片、{sum(counts.values())}个标注框，含1张帽子背景负样本。', '',
             '原来的3张用户标注图片保持不变。新增图片和框由助手对照原画面及用户示例核对，供试验使用；不视为用户确认的工步完成证据。', '',
             '局部样本处理：' + expanded['crop_policy'] + '。', '',
             '| 来源时间 | 训练样本 | 说明 |', '|---|---|---|']
    for entry in additions:
        lines.append(f'| {entry["time"]}秒 | [标注预览](previews/{Path(entry["name"]).stem}.png) | {entry["note"]} |')
    lines += ['', '另保留186、248、334秒原图作按类别限定的诊断，仅统计各图已完整核对的类别。',
              '它们没有进入本轮训练；来自同一录像且按已知问题挑选，不属于独立测试集。',
              '诊断标注不完整覆盖其余类别，不导出为训练标签。', '']
    (output / 'README.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'train_images': len(accepted), 'train_boxes': sum(counts.values()),
                      'output': str(output.resolve()), 'diagnostic_images': len(diagnostic_entries)}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=Path, default=ROOT / 'data/object_seed_v3')
    parser.add_argument('--frames', type=Path, default=ROOT / 'outputs/oil_tank_review/detail')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--additional-poses', action='store_true')
    parser.add_argument('--preserve-scale', action='store_true')
    args = parser.parse_args()
    build(args.seed, args.frames, args.output, args.additional_poses, args.preserve_scale)
