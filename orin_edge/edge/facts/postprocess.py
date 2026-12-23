"""保守地抑制「笔的局部框套在整笔框里」这类重复预测，并留下审计记录。

职责：同一支笔常被同时预测成整笔与局部片段；这里只在有把握时丢掉被包含的小框。
边界：只做几何与置信度比较，不看画面、不做判定；也不强制「一张图只有一支笔」。
"""


def suppress_pen_fragments(predictions, pen_class_id=14, containment=.9, confidence_ratio=.8):
    """保留可信的整笔框，丢掉嵌套在其中的局部片段框。

    predictions: [{'class_id','confidence','bbox_xyxy', …}]，原样返回被保留的预测（不改字段）。
    pen_class_id: 笔的类别编号；containment: 小框被大框包含的面积比例下限；
    confidence_ratio: 大框置信度相对小框的最低比例（大框明显更不可信时不删小框）。
    判定条件：小框面积不超过大框的 .7、包含比例达到 containment、大框置信度够高，三者同时满足才删。
    返回：(保留的预测列表, 被删记录列表)，每条删除记录含原预测、保留的对照框与原因，便于回查。
    """
    def area(prediction):
        """预测框的面积（宽高都可能为负值时按 0 计）。"""
        x1,y1,x2,y2 = prediction['bbox_xyxy']
        return max(0,x2-x1)*max(0,y2-y1)

    def intersection(a,b):
        """两个预测框的重叠面积。"""
        x1,y1,x2,y2 = a['bbox_xyxy']
        u1,v1,u2,v2 = b['bbox_xyxy']
        return max(0,min(x2,u2)-max(x1,u1))*max(0,min(y2,v2)-max(y1,v1))

    pens = sorted((i for i,p in enumerate(predictions) if p['class_id']==pen_class_id),
                  key=lambda i:area(predictions[i]), reverse=True)
    removed = {}
    for pos, bigger_index in enumerate(pens):
        if bigger_index in removed:
            continue
        bigger = predictions[bigger_index]
        for smaller_index in pens[pos+1:]:
            if smaller_index in removed:
                continue
            smaller = predictions[smaller_index]
            big_area, small_area = area(bigger), area(smaller)
            if (small_area > 0 and small_area <= .7*big_area
                    and intersection(bigger,smaller)/small_area >= containment
                    and bigger['confidence'] >= confidence_ratio*smaller['confidence']):
                removed[smaller_index] = {'prediction':smaller,'retained_prediction':bigger,
                                          'reason':'nested_partial_pen_box'}
    return [p for i,p in enumerate(predictions) if i not in removed], list(removed.values())
