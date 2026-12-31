"""漆笔关键点（笔头、笔尾）：从预测结果取出笔头事实，并提供蘸取/接触判据。

约定：关键点顺序是 [tip, tail]；笔头是否被挡住由类别表示（0 笔头可见，1 笔头不可见）。
边界：只做事实换算，不做判定；本模块不 import ultralytics／cv2。
"""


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
