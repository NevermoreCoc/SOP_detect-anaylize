"""Turn Makesense YOLO exports of wrench-head boxes into a 2-class detection dataset.

Class ids follow the label creation order in Makesense, given by --classes and
checked against the guide (0 = coupling/nut head, 1 = indicator head;
verified visually 2026-10-17). Images without a label file are, per the
annotator, frames where both heads are hidden or too blurred: they become
background samples. A wrench_head_unknown box excludes its image.
"""
import argparse
import csv
import hashlib
import json
import shutil
from pathlib import Path

from app.project_config import ROOT

CLASSES = ['wrench_head_coupling', 'wrench_head_indicator']


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_yolo(path, class_count):
    """Validated YOLO rows [(cls, cx, cy, w, h)]; raises on malformed lines."""
    rows = []
    for number, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 5:
            raise ValueError(f'{Path(path).name} 第{number}行应为5列')
        cls, values = int(parts[0]), [float(v) for v in parts[1:]]
        if not 0 <= cls < class_count:
            raise ValueError(f'{Path(path).name} 第{number}行类别 {cls} 超出范围')
        cx, cy, w, h = values
        if not (0 < w <= 1 and 0 < h <= 1 and 0 <= cx - w / 2 + 1e-6 and cx + w / 2 <= 1 + 1e-6
                and 0 <= cy - h / 2 + 1e-6 and cy + h / 2 <= 1 + 1e-6):
            raise ValueError(f'{Path(path).name} 第{number}行坐标越界')
        rows.append((cls, cx, cy, w, h))
    return rows


def in_ranges(time_s, ranges):
    return any(a <= time_s < b for a, b in ranges)


def build(source, output, annotation_classes, val_ranges=()):
    with (source / 'selection.csv').open(encoding='utf-8-sig', newline='') as handle:
        selection = list(csv.DictReader(handle))
    mapping = {i: CLASSES.index(name) for i, name in enumerate(annotation_classes) if name in CLASSES}
    unknown = [i for i, name in enumerate(annotation_classes) if name not in CLASSES]
    labels_dir = source / '标注'
    stray = sorted({p.stem for p in labels_dir.glob('*.txt')} - {Path(r['image']).stem for r in selection})
    if stray:
        raise ValueError(f'标注里有不在挑选清单中的图片：{stray[:5]}')
    rows, counts = [], {'boxes': [0] * len(CLASSES), 'background': 0, 'excluded_unknown': []}
    for row in selection:
        image = source / '图片' / row['image']
        if sha256(image) != row['sha256']:
            raise ValueError(f"{row['image']} 与挑选时的指纹不一致")
        label_path = labels_dir / f"{Path(row['image']).stem}.txt"
        boxes = read_yolo(label_path, len(annotation_classes)) if label_path.exists() else []
        if any(b[0] in unknown for b in boxes):
            counts['excluded_unknown'].append(row['image'])
            continue
        split = 'val' if in_ranges(float(row['time_s']), val_ranges) else 'train'
        (output / f'images/{split}').mkdir(parents=True, exist_ok=True)
        (output / f'labels/{split}').mkdir(parents=True, exist_ok=True)
        shutil.copy2(image, output / f'images/{split}' / row['image'])
        lines = [f'{mapping[b[0]]} ' + ' '.join(f'{v:.6f}' for v in b[1:]) for b in boxes]
        (output / f'labels/{split}' / f"{Path(row['image']).stem}.txt").write_text(
            ''.join(line + '\n' for line in lines), encoding='utf-8', newline='\n')
        for b in boxes:
            counts['boxes'][mapping[b[0]]] += 1
        counts['background'] += not boxes
        rows.append({'image': row['image'], 'time_s': row['time_s'], 'split': split,
                     'boxes': [CLASSES[mapping[b[0]]] for b in boxes]})
    val = 'images/val' if (output / 'images/val').is_dir() else 'images/train'
    (output / 'data.yaml').write_text(
        f'path: {output.resolve().as_posix()}\ntrain: images/train\nval: {val}\nnames:\n'
        + ''.join(f'  {i}: {name}\n' for i, name in enumerate(CLASSES)), encoding='utf-8', newline='\n')
    manifest = {'schema_version': 1, 'classes': CLASSES, 'annotation_classes': annotation_classes,
                'unlabeled_policy': 'background（标注者说明：两种扳头均被遮挡或模糊）',
                'partial_policy': '只标一种扳头的图照常使用（另一种遮挡或模糊）',
                'val_ranges': [list(r) for r in val_ranges], 'role': 'development_only',
                'role_note': '全部画面来自同一录像；val为同录像时间段留出，不是独立验证',
                'counts': {'boxes': dict(zip(CLASSES, counts['boxes'])), 'background_images': counts['background'],
                           'excluded_unknown': counts['excluded_unknown']}, 'images': rows}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
                                          encoding='utf-8', newline='\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description='把扳头框标注整理成两类检测数据集')
    parser.add_argument('--source', type=Path, default=ROOT / '图像标注_扳头')
    parser.add_argument('--classes', nargs='+', default=['wrench_head_coupling', 'wrench_head_indicator'],
                        help='Makesense导出的类别编号依次对应的名称')
    parser.add_argument('--val', type=float, nargs=2, action='append', default=[], metavar=('START', 'END'),
                        help='按时间段留出验证（秒），可重复')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    try:
        manifest = build(args.source, args.output, args.classes, [tuple(v) for v in args.val])
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    c = manifest['counts']
    print(f"{len(manifest['images'])} 张；框 {c['boxes']}；背景 {c['background_images']} 张；"
          f"val {sum(r['split'] == 'val' for r in manifest['images'])} 张：{args.output.resolve()}")


if __name__ == '__main__':
    main()
