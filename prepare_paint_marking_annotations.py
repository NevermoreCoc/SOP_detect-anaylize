"""Prepare original-size VOC annotation images for the two paint tools.

These are partial-class annotations, to be merged with existing labels before
training. A retained diagnostic frame must remain outside training.
"""
import csv
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent
TIMES = [314, 318, 320, 324, 330, 334, 338, 344]
NOTES = {
    314: '蘸漆画面', 318: '蘸漆画面', 320: '蘸漆画面',
    324: '标记画面', 330: '蘸漆画面', 334: '标记画面·保留复核',
    338: '油漆罐清晰·笔有运动模糊', 344: '标记画面·笔有遮挡',
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare():
    cache = ROOT / 'outputs/oil_tank_review/detail'
    metadata = json.loads((cache / 'metadata.json').read_text(encoding='utf-8'))
    if metadata['read_mode'] != 'sequential_decoded_timestamp':
        raise ValueError('Must use sequentially decoded frames with reliable timestamps')
    with (cache / 'frames.csv').open(encoding='utf-8-sig', newline='') as handle:
        rows = {float(row['time_s']): row for row in csv.DictReader(handle)}
    package = ROOT / '图像标注_紧固标识'
    if package.exists():
        raise FileExistsError('Refusing to overwrite annotation package')
    # Validate all inputs before creating the package.
    for timestamp in TIMES:
        row = rows[timestamp]
        if abs(float(row['actual_time_s']) - timestamp) > 1 / metadata['fps']:
            raise ValueError('Unreliable frame timestamp')
        with Image.open(cache / row['image']) as img:
            if img.size != (544, 960):
                raise ValueError('Unexpected source image size')
    pictures = package / '图片'
    pictures.mkdir(parents=True)
    (package / '标注').mkdir()
    (package / '预览').mkdir()
    records = []
    for timestamp in TIMES:
        row = rows[timestamp]
        source = cache / row['image']
        name = f'paint_{timestamp:07.2f}.jpg'
        target = pictures / name
        shutil.copyfile(source, target)
        if digest(target) != digest(source):
            raise ValueError('Original image was changed')
        original_annotation = ROOT / 'data/object_fullframe_v2/annotations_voc' / source.with_suffix('.xml').name
        records.append({
            'image': f'图片/{name}', 'expected_xml': f'标注/{target.stem}.xml',
            'time_s': timestamp, 'actual_time_s': float(row['actual_time_s']),
            'frame_idx': int(row['frame_idx']), 'source_image': str(source.resolve()),
            'sha256': digest(target), 'width': 544, 'height': 960,
            'source_existing_voc': str(original_annotation) if original_annotation.exists() else None,
            'role': 'reserved_diagnostics' if timestamp == 334 else 'annotation_candidate',
            'review_note': NOTES[timestamp],
            'annotation_status': 'user_pending',
        })
    manifest = {
        'purpose': '仅补充红色油漆罐、油漆笔两个对象的人工框标注',
        'source_video': metadata['source_video'], 'read_mode': metadata['read_mode'],
        'annotation_format': 'Pascal VOC XML',
        'annotation_scope': ['红色油漆罐', '油漆笔'],
        'completeness': 'partial_classes_only', 'training_eligible_alone': False,
        'merge_policy': '按源图SHA256合并原有类别标注；新图需补齐其他目标类别后才能训练；模糊或遮挡不能可靠标注的目标需复核或排除；334秒诊断图继续保留，禁止进入训练。',
        'sop_rule': {
            'paint_dip_minimum_per_cycle': 1,
            'paint_dip_before_first_mark': True,
            'required_mark_targets': ['coupling_A', 'coupling_B', 'indicator'],
            'dip_before_every_mark_required': False,
            'single_frame_overlap_proves_dip': False,
            'automatic_action_recognition_implemented': False,
        },
        'images': records,
    }
    (package / 'annotation_scope.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    (package / '类别.txt').write_text('红色油漆罐\n油漆笔\n', encoding='utf-8')
    (package / '标注说明.md').write_text('''# 紧固标识：补充两类对象标注

共8张原图，尺寸544×960，来自视频05:14～05:44。图片未裁剪、缩放或覆盖文字。

1. 在标注工具中打开“图片”文件夹，格式选Pascal VOC（XML）。
2. 本组只标两个类别，名称照抄：**红色油漆罐**、**油漆笔**。一张图中两个对象都能辨认时，各画一个框。
3. 导出到同级“标注”文件夹，XML与图片同名。例如：图片/paint_0314.00.jpg 对应 标注/paint_0314.00.xml。
4. 全部保存后，在聊天里回复“紧固标识标注完成”即可，我会直接读取。原图片和文件名保留。

## 怎样画框

| 类别 | 画框范围 |
|---|---|
| 红色油漆罐 | 框住用于蘸漆的罐体及罐口；桌上分离的圆形罐盖不放入这个框。手遮住部分时，框贴合能辨认的罐体范围，若工具支持则勾选occluded。 |
| 油漆笔 | 框住同一支笔能辨认的整体范围，包含笔杆与可见笔头；不要只框笔尖。框紧贴目标外接矩形；手遮挡的部分不凭空延伸。若工具支持则勾选occluded。 |

338秒的笔有运动模糊，344秒的笔有遮挡。若无法辨认边界，可以跳过该对象，告诉我具体文件名；该图仍可标清楚的油漆罐，我会复核后决定是否纳入训练。

预览/总览.jpg只供浏览，不需要标注。图片目录中的8张原图才是标注对象；无需标其他已有类别。

## 这批标注的用途

先让检测模型辨认罐和笔。蘸漆至少一次及三个不同位置的标记，需要结合连续视频检查；静态框重叠不能证明动作已完成。

本批是两类对象的补充标注，不能直接当作所有类别都已标完整的训练集。我接收后会合并原有类别标注并核对遗漏。334秒图片原本用于诊断，将继续单独保留。
''', encoding='utf-8')
    font_path = 'C:/Windows/Fonts/msyh.ttc'
    title_font = ImageFont.truetype(font_path, 28)
    label_font = ImageFont.truetype(font_path, 17)
    small_font = ImageFont.truetype(font_path, 15)
    sheet = Image.new('RGB', (1120, 1130), '#eeeeee')
    draw = ImageDraw.Draw(sheet)
    draw.text((15, 12), '紧固标识：8张待标注原图', font=title_font, fill='#222222')
    draw.text((15, 50), '类别：红色油漆罐、油漆笔；罐盖不用标。原图在“图片”文件夹。', font=label_font, fill='#333333')
    for index, timestamp in enumerate(TIMES):
        x = 8 + index % 4 * 278
        y = 84 + index // 4 * 518
        draw.text((x, y), f'{index + 1}. 05:{timestamp % 60:02d}  {NOTES[timestamp]}', font=small_font, fill='#333333')
        with Image.open(pictures / f'paint_{timestamp:07.2f}.jpg') as original:
            thumb = original.resize((272, 480), Image.Resampling.LANCZOS)
            sheet.paste(thumb, (x, y + 26))
    sheet.save(package / '预览/总览.jpg', quality=95)
    zip_path = ROOT / '图像标注_紧固标识_8张.zip'
    if zip_path.exists():
        raise FileExistsError('Refusing to overwrite existing archive')
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(package.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(ROOT).as_posix())
        archive.writestr('图像标注_紧固标识/标注/', '')
    print(json.dumps({'images': len(records), 'annotations_received': 0,
                      'package': str(package), 'zip': str(zip_path),
                      'preview': str(package / '预览/总览.jpg')}, ensure_ascii=False))


if __name__ == '__main__':
    prepare()
