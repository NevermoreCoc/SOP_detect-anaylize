"""Turn Makesense pen tip/tail points into a YOLO-pose dataset (2 keypoints, tip-visible / tip-hidden classes).

Images without any point must be classified explicitly: "negative" (no pen
in the frame) or "exclude" (the annotator could not judge; left out). Source images and
the CSV are fingerprinted; the pen box joins the detector's pen box (when that
frame has one) with the clicked points.
"""
import argparse
import csv
import hashlib
import json
import shutil
from pathlib import Path

from app.dataset.pen_keypoints import CLASSES, group_instances, pen_box, read_points, yolo_pose_line
from app.project_config import ROOT


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def detector_boxes(path):
    boxes = {}
    if path and Path(path).is_file():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            pens = [p for p in record['predictions'] if p['class_name'] == 'paint_pen']
            if pens:
                boxes[f"frame_{record['source_time_s']:07.2f}.jpg"] = max(pens, key=lambda p: p['confidence'])['bbox_xyxy']
    return boxes


def build(source, points_csv, detections, output, unlabeled='reject', val_from=None):
    with (source / 'selection.csv').open(encoding='utf-8-sig', newline='') as handle:
        selection = list(csv.DictReader(handle))
    images = group_instances(read_points(points_csv))
    selected = {row['image']: row for row in selection}
    unknown = sorted(set(images) - set(selected))
    if unknown:
        raise ValueError(f'标注里有不在挑选清单中的图片：{unknown[:5]}')
    missing = sorted(set(selected) - set(images))
    if missing and unlabeled not in ('negative', 'exclude'):
        raise ValueError(f'{len(missing)} 张图没有任何点：{missing[:8]}…；用 --unlabeled negative（无笔）或 exclude（无法判断）说明')
    boxes = detector_boxes(detections)
    rows, excluded = [], []
    for name, row in selected.items():
        if name not in images and unlabeled == 'exclude':
            excluded.append(name)
            continue
        split = 'val' if val_from is not None and float(row['time_s']) >= val_from else 'train'
        (output / f'images/{split}').mkdir(parents=True, exist_ok=True)
        (output / f'labels/{split}').mkdir(parents=True, exist_ok=True)
        image = source / '图片' / name
        if sha256(image) != row['sha256']:
            raise ValueError(f'{name} 与挑选时的指纹不一致')
        shutil.copy2(image, output / f'images/{split}' / name)
        label = ''
        if name in images:
            item = images[name]
            label = yolo_pose_line(item, pen_box(item, boxes.get(name))) + '\n'
        (output / f'labels/{split}' / f'{Path(name).stem}.txt').write_text(label, encoding='utf-8', newline='\n')
        rows.append({'image': name, 'time_s': row['time_s'], 'split': split, 'labeled': name in images,
                     'tip_hidden': images[name]['tip_hidden'] if name in images else None,
                     'tail_labeled': name in images and 'tail' in images[name],
                     'detector_box_used': name in boxes and name in images})
    val = 'images/val' if (output / 'images/val').is_dir() else 'images/train'
    (output / 'data.yaml').write_text(
        f'path: {output.resolve().as_posix()}\ntrain: images/train\nval: {val}\n'
        'kpt_shape: [2, 3]\nflip_idx: [0, 1]\nnames:\n' + ''.join(f'  {k}: {v}\n' for k, v in CLASSES.items()),
        encoding='utf-8', newline='\n')
    manifest = {'schema_version': 1, 'keypoints': ['tip', 'tail'], 'classes': CLASSES,
                'points_csv_sha256': sha256(points_csv), 'source_selection_sha256': sha256(source / 'selection.csv'),
                'role': 'development_only',
                'role_note': '全部画面来自已训练检测器的同一录像。' + (
                    f'val为{val_from}秒之后的同录像时间段，不是独立验证' if val_from is not None
                    else '框架val与训练图相同，只能做训练回看'),
                'unlabeled_policy': unlabeled, 'excluded_unjudgeable': excluded, 'val_from_s': val_from,
                'images': rows}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description='把笔头／笔尾点标注整理成YOLO-pose数据集')
    parser.add_argument('--source', type=Path, default=ROOT / '图像标注_笔头关键点')
    parser.add_argument('--points', type=Path, required=True, help='Makesense导出的点标注CSV')
    parser.add_argument('--detections', type=Path,
                        default=ROOT / 'outputs/paint_action_review_20261014_01/detections/detections.jsonl')
    parser.add_argument('--unlabeled', choices=['reject', 'negative', 'exclude'], default='reject',
                        help='没有点的图片：reject报错；negative视为画面中没有笔；exclude视为无法判断并排除')
    parser.add_argument('--val-from', type=float, help='该时间（秒）及之后的画面放入val，按时间段留出')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    try:
        manifest = build(args.source, args.points, args.detections, args.output, args.unlabeled, args.val_from)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    labeled = [r for r in manifest['images'] if r['labeled']]
    print(f"{len(manifest['images'])} 张，有笔 {len(labeled)} 张（笔头被遮挡 {sum(r['tip_hidden'] for r in labeled)} 张），"
          f"排除无法判断 {len(manifest['excluded_unjudgeable'])} 张，val {sum(r['split'] == 'val' for r in manifest['images'])} 张："
          f"{args.output.resolve()}")


if __name__ == '__main__':
    main()
