"""Frame-level recognition primitives and the debounced run segmentation.

Every primitive returns a three-valued state per frame: True, False, or None
(what it needs was not detected). Objects are the recipe's logical objects;
a Frame resolves them to boxes through the station binding, so detector
class names never appear here. Parameters are documented in
config/recognition/primitives.v1.json.
"""
import math

from hand_facts import box_distance
from pen_keypoints import tip_in_region, tip_on_box


def intersects(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def overlap_area(a, b):
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def center(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


class Frame:
    """One sampled frame: detections per model, hand grip points and keypoint records."""

    def __init__(self, time_s, predictions, grips, keypoints, objects):
        self.time_s = time_s
        self.predictions = predictions    # {model id: [prediction]}
        self.grips = grips                # [(x, y)]; empty when no hand was detected
        self.keypoints = keypoints        # {model id: record or None}; a missing key means not predicted
        self.objects = objects            # binding objects

    def all_boxes(self, obj):
        """Every box of this object, highest confidence first, as (box, confidence)."""
        spec = self.objects[obj]
        found = [(p['bbox_xyxy'], p['confidence']) for p in self.predictions.get(spec['model'], [])
                 if p['class_name'] in spec['classes']]
        return sorted(found, key=lambda x: -x[1])

    def boxes(self, obj):
        """Boxes used for judgment: one (the most confident) for a single-instance object."""
        found = [b for b, _ in self.all_boxes(obj)]
        return found[:1] if self.objects[obj].get('instances', 'single') == 'single' else found

    def best(self, obj):
        found = self.all_boxes(obj)
        return found[0][0] if found else None

    def keypoint(self, obj):
        """(predicted, record): predicted is False when the keypoint model has no output for this time."""
        model = self.objects[obj].get('keypoints')
        if model is None or model not in self.keypoints:
            return False, None
        return True, self.keypoints[model]


def is_held(box, grips, ratio):
    diagonal = ((box[2] - box[0]) ** 2 + (box[3] - box[1]) ** 2) ** .5
    return any(box_distance(g, box) <= ratio * diagonal for g in grips)


def held(params, frame, ratio):
    if not frame.grips:
        return None
    if 'anyOf' in params:
        present = [b for obj in params['anyOf'] for b in frame.boxes(obj)]
        if not present:
            return None
        return any(is_held(b, frame.grips, ratio) for b in present)
    for obj in params['allOf']:
        candidates = frame.boxes(obj)
        if not candidates:
            return None
        if not any(is_held(b, frame.grips, ratio) for b in candidates):
            return False
    return True


def not_held(params, frame, ratio):
    if not frame.grips:
        return None
    return not any(is_held(b, frame.grips, ratio) for obj in params['objects'] for b in frame.boxes(obj))


def contact(params, frame, min_keypoint_confidence):
    """(state, hits, area): hits are the (object, box) targets touched; area the largest box overlap."""
    targets = [(obj, b) for obj in params['to'] for b in frame.boxes(obj)]
    absent = None if params.get('absentTarget', 'unknown') == 'unknown' else False
    if params.get('point', 'box') == 'tip':
        predicted, record = frame.keypoint(params['from'][0])
        if not predicted or record is None or record['box_conf'] < min_keypoint_confidence:
            return None, [], 0.0
        if not targets:
            return absent, [], 0.0
        hits = [(obj, b) for obj, b in targets if tip_on_box(record, b, min_keypoint_confidence)]
        return bool(hits), hits, 0.0
    sources = [b for obj in params['from'] for b in frame.boxes(obj)]
    if not sources:
        return None, [], 0.0
    if not targets:
        return absent, [], 0.0
    hits = [(obj, b) for obj, b in targets if any(intersects(s, b) for s in sources)]
    area = max((overlap_area(s, b) for s in sources for _, b in targets), default=0.0)
    return bool(hits), hits, area


def region_box(frame, region):
    box = frame.best(region['of'])
    if box is None:
        return None
    if region.get('part', 'box') == 'upperHalf':
        box = [box[0], box[1], box[2], (box[1] + box[3]) / 2]
    return box


def in_region(params, frame, min_keypoint_confidence):
    region = params['region']
    if params.get('point', 'box') == 'hiddenTip':
        predicted, record = frame.keypoint(params['subject'])
        if not predicted:
            return None
        box = region_box(frame, region)
        if box is None:
            return None
        # rimMargin is a fraction of the whole object height: hidden tips are clicked on the rim.
        full = frame.best(region['of'])
        margin = region.get('rimMargin', 0) * (full[3] - full[1])
        return tip_in_region(record, [box[0], box[1] - margin, box[2], box[3]], min_keypoint_confidence)
    subject = frame.best(params['subject'])
    box = region_box(frame, region)
    if subject is None or box is None:
        return None
    return intersects(subject, box)


def identities(frame, obj, rule):
    """{box tuple: physical target} for the visible boxes of an object; empty when undecidable."""
    if rule['rule'] == 'single':
        return {tuple(b): rule['target'] for b in frame.boxes(obj)}
    reference = frame.best(rule['reference'])
    candidates = [b for b, _ in frame.all_boxes(obj)][:2]
    if reference is None or len(candidates) < 2:
        return {}
    rc = center(reference)
    a, b = sorted(candidates, key=lambda box: math.dist(center(box), rc))
    if math.isclose(math.dist(center(a), rc), math.dist(center(b), rc)):
        return {}
    return {tuple(a): rule['nearer'], tuple(b): rule['farther']}


def runs(times, states, debounce, max_unknown=None):
    """Debounced inside-runs over three-valued states.

    Unknown frames neither enter nor leave, and they interrupt a debounce
    streak: "consecutive" means consecutive in time. A run is complete only
    if the object was seen outside before entering and seen leaving afterwards.
    With max_unknown, more than that many unknown frames in a row close the
    run at its last confirmed frame, without an observed exit.
    Returns (start_index, end_index_exclusive, complete).
    """
    out, inside, start, seen_outside, streak_in, streak_out = [], False, None, False, [], []
    unknown, last_true = 0, None
    for i, state in enumerate(states):
        if state is None:
            streak_in, streak_out = [], []
            unknown += 1
            if inside and max_unknown is not None and unknown > max_unknown:
                out.append((start, last_true + 1, False))
                inside, seen_outside = False, False
            continue
        unknown = 0
        if state:
            last_true = i
        if not inside:
            if state:
                streak_in.append(i)
                if len(streak_in) >= debounce:
                    inside, start, streak_out = True, streak_in[0], []
                    entered_after_outside = seen_outside
            else:
                streak_in, seen_outside = [], True
        else:
            if state:
                streak_out = []
            else:
                streak_out.append(i)
                if len(streak_out) >= debounce:
                    out.append((start, streak_out[0], entered_after_outside))
                    inside, streak_in, seen_outside = False, [], True
    if inside:
        out.append((start, len(states), False))
    return out
