"""Turn Makesense pen tip/tail points into a YOLO-pose dataset (2 keypoints, tip-visible / tip-hidden classes).

Images without any point become "no pen" samples only when listed in the
selection and explicitly accepted with --accept-unlabeled. Source images and
the CSV are fingerprinted; the pen box joins the detector's pen box (when that
frame has one) with the clicked points.
"""
import argparse
import csv
import hashlib
import json
import shutil
from pathlib import Path

from pen_keypoints import CLASSES, group_instances, pen_box, read_points, yolo_pose_line
from project_config import ROOT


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


def build(source, points_csv, detections, output, accept_unlabeled):
    with (source / 'selection.csv').open(encoding='utf-8-sig', newline='') as handle:
        selection = list(csv.DictReader(handle))
    images = group_instances(read_points(points_csv))
    selected = {row['image']: row for row in selection}
    unknown = sorted(set(images) - set(selected))
    if unknown:
        raise ValueError(f'标注里有不在挑选清单中的图片：{unknown[:5]}')
    unlabeled = sorted(set(selected) - set(images))
    if unlabeled and not accept_unlabeled:
        raise ValueError(f'{len(unlabeled)} 张图没有任何点：{unlabeled[:8]}…；确认这些图里确实没有笔后加 --accept-unlabeled')
    boxes = detector_boxes(detections)
    (output / 'images/train').mkdir(parents=True)
    (output / 'labels/train').mkdir(parents=True)
    rows = []
    for name, row in selected.items():
        image = source / '图片' / name
        if sha256(image) != row['sha256']:
            raise ValueError(f'{name} 与挑选时的指纹不一致')
        shutil.copy2(image, output / 'images/train' / name)
        label = ''
        if name in images:
            item = images[name]
            label = yolo_pose_line(item, pen_box(item, boxes.get(name))) + '\n'
        (output / 'labels/train' / f'{Path(name).stem}.txt').write_text(label, encoding='utf-8', newline='\n')
        rows.append({'image': name, 'time_s': row['time_s'], 'labeled': name in images,
                     'tip_hidden': images[name]['tip_hidden'] if name in images else None,
                     'tail_labeled': name in images and 'tail' in images[name],
                     'detector_box_used': name in boxes and name in images})
    (output / 'data.yaml').write_text(
        f'path: {output.resolve().as_posix()}\ntrain: images/train\nval: images/train\n'
        'kpt_shape: [2, 3]\nflip_idx: [0, 1]\nnames:\n' + ''.join(f'  {k}: {v}\n' for k, v in CLASSES.items()),
        encoding='utf-8', newline='\n')
    manifest = {'schema_version': 1, 'keypoints': ['tip', 'tail'], 'classes': CLASSES,
                'points_csv_sha256': sha256(points_csv), 'source_selection_sha256': sha256(source / 'selection.csv'),
                'role': 'development_only',
                'role_note': '全部画面来自已训练检测器的同一录像；框架val与训练图相同，只能做训练回看',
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
    parser.add_argument('--accept-unlabeled', action='store_true', help='确认没有点的图片都是“画面中没有笔”')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    try:
        manifest = build(args.source, args.points, args.detections, args.output, args.accept_unlabeled)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    labeled = [r for r in manifest['images'] if r['labeled']]
    print(f"{len(manifest['images'])} 张，有笔 {len(labeled)} 张（笔头被遮挡 {sum(r['tip_hidden'] for r in labeled)} 张）：{args.output.resolve()}")


if __name__ == '__main__':
    main()
