"""漆笔关键点（笔头、笔尾）：标注解析、YOLO-pose 标签生成与笔头事实。

职责：把 Makesense 点标注读成「一图一支笔」，生成 YOLO-pose 训练行，并从预测结果里取出笔头事实。
标注标签：
  pen_tip / pen_tip_hidden    笔头可见／看不见（点在笔消失的位置）
  pen_tail / pen_tail_hidden  笔尾可见／看不见（点在它消失的位置）
约定：关键点顺序是 [tip, tail]；点过的点都参与监督（visibility 2），没点过的笔尾记为 0。
笔头是否被挡住由类别表示（0 笔头可见，1 笔头不可见）：ultralytics pose 训练不会从关键点标志里
学到「可见／被挡」，只区分「标了／没标」。
边界：只做标注与事实换算，不做判定；本模块不 import ultralytics／cv2。
"""
import csv
import math
from pathlib import Path

LABELS = {'pen_tip': ('tip', False), 'pen_tip_hidden': ('tip', True), 'pen_tail': ('tail', False),
          'pen_tail_hidden': ('tail', True)}
CLASSES = {0: 'paint_pen_tip_visible', 1: 'paint_pen_tip_hidden'}
KEYPOINTS = ('tip', 'tail')


def read_points(path):
    """读取 Makesense 点标注 CSV（列：label_name, point_x, point_y, image_name, image_width, image_height）。

    返回：[{'label','x','y','image','width','height','line'}]，行号用于报错定位。
    异常：列数不足、标签不在 LABELS 内时抛 ValueError。
    """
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
    """按图聚合成笔实例（一张图只标一支笔）。返回 {图名: {'tip': (x,y,v), 'tail': …, 尺寸}}。

    异常：同一图尺寸前后不一致、点位越界、同一图出现两个同名点、缺少笔头点时抛 ValueError
    （看不见笔头时应当用 pen_tip_hidden 标在笔消失处）。
    """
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
    """笔的框：关键点（与可选的检测框）的外接框再加一圈外边距。

    detector_box: 若给了检测器框就一并取外接；margin_ratio: 外边距占外接框对角线的比例；
    min_margin: 外边距的下限（像素）。结果会被裁到图像范围内。
    返回：[x0, y0, x1, y1]。
    """
    points = [item[k][:2] for k in KEYPOINTS if k in item]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    if detector_box is not None:
        xs += [detector_box[0], detector_box[2]]
        ys += [detector_box[1], detector_box[3]]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    margin = max(min_margin, margin_ratio * math.hypot(x1 - x0, y1 - y0))
    return [max(0, x0 - margin), max(0, y0 - margin), min(item['width'], x1 + margin), min(item['height'], y1 + margin)]


def yolo_pose_line(item, box):
    """生成 YOLO-pose 的一行标签（已归一化）：'cls cx cy w h  tip_x tip_y v  tail_x tail_y v'。

    类别 cls 为 1 表示笔头不可见；没标的点写 0 0 0。返回 str。
    """
    w, h = item['width'], item['height']
    values = [(box[0] + box[2]) / 2 / w, (box[1] + box[3]) / 2 / h, (box[2] - box[0]) / w, (box[3] - box[1]) / h]
    for name in KEYPOINTS:
        if name in item:
            x, y, v = item[name]
            values += [x / w, y / h, v]
        else:
            values += [0.0, 0.0, 0]
    return f"{int(item['tip_hidden'])} " + ' '.join(f'{v:.6f}' if isinstance(v, float) else str(v) for v in values)


def to_record(time_s, result):
    """一帧预测里最好的一支笔：类别、框置信度、笔头与笔尾的 [x, y, conf]。

    result: ultralytics 的预测结果；取框置信度最高的那支笔。
    返回：{'source_time_s', 'pen': {'cls','box_conf','box','tip','tail'}}；没有笔时 pen 为 None。
    """
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return {'source_time_s': time_s, 'pen': None}
    i = int(boxes.conf.argmax())
    xy = result.keypoints.xy[i].tolist()
    conf = result.keypoints.conf[i].tolist() if result.keypoints.conf is not None else [None, None]
    return {'source_time_s': time_s, 'pen': {
        'cls': int(boxes.cls[i]), 'box_conf': float(boxes.conf[i]), 'box': boxes.xyxy[i].tolist(),
        'tip': [*xy[0], conf[0]], 'tail': [*xy[1], conf[1]]}}


def tip_in_region(prediction, region, min_confidence):
    """由笔的预测得到「蘸」这一事实：笔头不可见（类别 1）且落点在区域内。

    prediction: {'cls': 0|1, 'box_conf': float, 'tip': [x, y, conf]} 或 None；
    region: [x0, y0, x1, y1]；min_confidence: 框置信度下限。
    关键约束：笔尖可见但停在区域里（笔搭在罐沿上）不算蘸。
    返回：True / False / None（没有可信的笔时无法判断）。
    """
    if prediction is None or prediction['box_conf'] < min_confidence:
        return None
    x, y, _ = prediction['tip']
    return prediction['cls'] == 1 and region[0] <= x <= region[2] and region[1] <= y <= region[3]


def tip_on_box(prediction, box, min_confidence):
    """接触类事实：笔头点（可见或不可见）落在目标框上。

    prediction: 同 tip_in_region；box: 目标框；min_confidence: 框置信度下限。
    返回：True / False / None（没有可信的笔）。
    """
    if prediction is None or prediction['box_conf'] < min_confidence:
        return None
    x, y, _ = prediction['tip']
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]
