"""Conservative suppression of nested pen-part predictions, with an audit trail."""


def suppress_pen_fragments(predictions, pen_class_id=14, containment=.9, confidence_ratio=.8):
    """Keep credible whole-pen boxes; do not impose one pen per image."""
    def area(prediction):
        x1,y1,x2,y2 = prediction['bbox_xyxy']
        return max(0,x2-x1)*max(0,y2-y1)

    def intersection(a,b):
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
