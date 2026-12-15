"""Paint-pen keypoints (tip, tail): annotation parsing, YOLO-pose labels and tip facts.

Annotation labels (Makesense point export):
  pen_tip / pen_tip_hidden    tip visible, or tip hidden (clicked where the pen disappears)
  pen_tail / pen_tail_hidden  tail visible, or tail hidden (clicked where it disappears)
Keypoint order is [tip, tail]; every clicked point is supervised (visibility 2),
an unclicked tail is 0. Whether the tip is hidden is the pen's class (0 = tip
visible, 1 = tip hidden): ultralytics pose training does not learn visible vs
hidden from keypoint flags, only labeled vs not. No ultralytics / cv2 imports.
"""
import csv
import math
from pathlib import Path

LABELS = {'pen_tip': ('tip', False), 'pen_tip_hidden': ('tip', True), 'pen_tail': ('tail', False),
          'pen_tail_hidden': ('tail', True)}
CLASSES = {0: 'paint_pen_tip_visible', 1: 'paint_pen_tip_hidden'}
KEYPOINTS = ('tip', 'tail')


def read_points(path):
    """Makesense point CSV: label_name, point_x, point_y, image_name, image_width, image_height."""
    rows = []
    with Path(path).open(encoding='utf-8-sig', newline='') as handle:
        for line, row in enumerate(csv.reader(handle), 1):
            if not row or (line == 1 and row[0].strip() == 'label_name'):
                continue
            if len(row) < 6:
                raise ValueError(f'第{line}行列数不足，应为 label_name,point_x,point_y,image_name,image_width,image_height')
            label, x, y, image, width, height = (v.strip() for v in row[:6])
            if label not in LABELS:
                raise ValueError(f'第{line}行未知标签 {label}；只允许 {sorted(LABELS)}')
            rows.append({'label': label, 'x': float(x), 'y': float(y), 'image': image,
                         'width': int(float(width)), 'height': int(float(height)), 'line': line})
    return rows


def group_instances(rows):
    """One pen per image (step 6 uses one pen). Returns {image: {'tip': (x,y,v), 'tail': ..., size}}."""
    images = {}
    for r in rows:
        item = images.setdefault(r['image'], {'width': r['width'], 'height': r['height']})
        if (item['width'], item['height']) != (r['width'], r['height']):
            raise ValueError(f'{r["image"]} 的图像尺寸前后不一致')
        if not (0 <= r['x'] <= r['width'] and 0 <= r['y'] <= r['height']):
            raise ValueError(f'第{r["line"]}行点位越界')
        name, hidden = LABELS[r['label']]
        if name in item:
            raise ValueError(f'{r["image"]} 有多个{name}点；每张图只标一支笔的笔头和笔尾各一个')
        item[name] = (r['x'], r['y'], 2)
        if name == 'tip':
            item['tip_hidden'] = hidden
    for image, item in images.items():
        if 'tip' not in item:
            raise ValueError(f'{image} 缺少笔头点（看不见时用 pen_tip_hidden 标在笔消失处）')
    return images


def pen_box(item, detector_box=None, margin_ratio=0.1, min_margin=8):
    """Box around the pen: detector box (if any) united with keypoints, plus a margin."""
    points = [item[k][:2] for k in KEYPOINTS if k in item]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    if detector_box is not None:
        xs += [detector_box[0], detector_box[2]]
        ys += [detector_box[1], detector_box[3]]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    margin = max(min_margin, margin_ratio * math.hypot(x1 - x0, y1 - y0))
    return [max(0, x0 - margin), max(0, y0 - margin), min(item['width'], x1 + margin), min(item['height'], y1 + margin)]


def yolo_pose_line(item, box):
    """'cls cx cy w h  tip_x tip_y v  tail_x tail_y v', normalized; cls 1 when the tip is hidden."""
    w, h = item['width'], item['height']
    values = [(box[0] + box[2]) / 2 / w, (box[1] + box[3]) / 2 / h, (box[2] - box[0]) / w, (box[3] - box[1]) / h]
    for name in KEYPOINTS:
        if name in item:
            x, y, v = item[name]
            values += [x / w, y / h, v]
        else:
            values += [0.0, 0.0, 0]
    return f"{int(item['tip_hidden'])} " + ' '.join(f'{v:.6f}' if isinstance(v, float) else str(v) for v in values)


def tip_in_region(prediction, region, min_confidence):
    """Dip fact from a predicted pen: tip hidden (class 1) at a point inside the region.

    prediction: {'cls': 0|1, 'box_conf': float, 'tip': [x, y, conf]} or None.
    A visible tip resting in the region (the pen on the rim) is not a dip.
    Returns True / False / None (no confident pen).
    """
    if prediction is None or prediction['box_conf'] < min_confidence:
        return None
    x, y, _ = prediction['tip']
    return prediction['cls'] == 1 and region[0] <= x <= region[2] and region[1] <= y <= region[3]


def tip_on_box(prediction, box, min_confidence):
    """Mark contact: the tip point (visible or not) lies on the target box."""
    if prediction is None or prediction['box_conf'] < min_confidence:
        return None
    x, y, _ = prediction['tip']
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]
