"""Frame-level recognition primitives and the debounced run segmentation.

Every primitive returns a three-valued state per frame: True, False, or None
(what it needs was not detected). Objects are the recipe's logical objects;
a Frame resolves them to boxes through the station binding, so detector
class names never appear here. Parameters are documented in
config/recognition/primitives.v1.json.
"""
import math

from app.recognition.hand_facts import box_distance
from app.dataset.pen_keypoints import tip_in_region, tip_on_box

OCCLUSION_REACH = 0.5   # a hand within half the box diagonal of an object counts as at the object


def intersects(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def overlap_area(a, b):
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def center(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


class Frame:
    """One sampled frame: detections per model, hand grip points and keypoint records."""

    def __init__(self, time_s, predictions, grips, keypoints, objects, hands=None):
        self.time_s = time_s
        self.predictions = predictions    # {model id: [prediction]}
        self.grips = grips                # [(x, y)]; empty when no hand was detected
        self.keypoints = keypoints        # {model id: record or None}; a missing key means not predicted
        self.objects = objects            # binding objects
        # hand_facts() per hand (grip, wrist, curl); without landmarks only the grip is known.
        self.hands = hands if hands is not None else [{'grip': g, 'wrist': None, 'curl': None} for g in grips]
        self.previous = None              # the frame sampled before this one (see link)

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


def link(frames):
    """Chain each frame to the one before it, for conditions that look back in time."""
    for before, after in zip(frames, frames[1:]):
        after.previous = before
    return frames


def history(frame, count):
    """The `count` frames before this one, newest first (fewer at the start)."""
    out, prev = [], frame.previous
    while prev is not None and len(out) < count:
        out.append(prev)
        prev = prev.previous
    return out


def is_held(box, grips, ratio):
    diagonal = ((box[2] - box[0]) ** 2 + (box[3] - box[1]) ** 2) ** .5
    return any(box_distance(g, box) <= ratio * diagonal for g in grips)


def gripping(frame, min_curl=None):
    """Grip points of the hands closed at least min_curl; None when curl is unknown for every hand."""
    if min_curl is None:
        return frame.grips
    known = [h for h in frame.hands if h.get('curl') is not None]
    if not known:
        return None
    return [h['grip'] for h in known if h['curl'] >= min_curl]


def held(params, frame, ratio):
    if not frame.grips:
        return None
    grips = gripping(frame, params.get('minCurl'))
    if grips is None:
        return None
    if 'anyOf' in params:
        present = [b for obj in params['anyOf'] for b in frame.boxes(obj)]
        if not present:
            return None
        return any(is_held(b, grips, ratio) for b in present)
    for obj in params['allOf']:
        candidates = frame.boxes(obj)
        if not candidates:
            return None
        if not any(is_held(b, grips, ratio) for b in candidates):
            return False
    return True


def _held_any(objects, frame, ratio):
    return held({'anyOf': objects}, frame, ratio)


def picked_up(params, frame, ratio):
    """Held now, and seen not held within the last withinFrames frames: the moment of picking up.

    After Wang, Liu & Hsu (IJAMT 2026), whose motions are presence changes
    ("GPU 1>>0, HoldingGPU 0>>1"). True for about withinFrames frames after the change.
    """
    now = _held_any(params['objects'], frame, ratio)
    if now is not True:
        return now
    before = [_held_any(params['objects'], f, ratio) for f in history(frame, params.get('withinFrames', 10))]
    if False in before:
        return True
    return None if all(s is None for s in before) else False


def put_down(params, frame, ratio):
    """Seen not held now, and held within the last withinFrames frames: the moment of putting down."""
    now = _held_any(params['objects'], frame, ratio)
    if now is not False:
        return None if now is None else False
    before = [_held_any(params['objects'], f, ratio) for f in history(frame, params.get('withinFrames', 10))]
    if True in before:
        return True
    return None if all(s is None for s in before) else False


def hand_motion(params, frame):
    """The hand near an object keeps moving relative to it (wiping, turning), over the last withinFrames frames.

    Position is the nearest grip relative to the object's box centre, in object
    diagonals, so the object moving or turning with the hand does not count.
    minSpeed: mean movement per frame; minBackAndForth: path length over net
    displacement (1 for a straight stroke, larger for back and forth).
    Unknown when fewer than half the frames show both the object and a hand near it.
    """
    window = params.get('withinFrames', 10)
    reach = params.get('reach', OCCLUSION_REACH)
    points = []
    for f in [frame] + history(frame, window - 1):
        box = next((b for obj in params['near'] for b in f.boxes(obj)), None)
        if box is None or not f.grips:
            points.append(None)
            continue
        diagonal = math.hypot(box[2] - box[0], box[3] - box[1]) or 1.0
        near = [g for g in f.grips if box_distance(g, box) <= reach * diagonal]
        if not near:
            points.append(None)
            continue
        c = center(box)
        g = min(near, key=lambda p: box_distance(p, box))
        points.append(((g[0] - c[0]) / diagonal, (g[1] - c[1]) / diagonal))
    seen = [p for p in points if p is not None]
    if len(seen) < max(2, window // 2):
        return None
    path = sum(math.dist(a, b) for a, b in zip(seen, seen[1:]))
    if path / (len(seen) - 1) < params.get('minSpeed', 0.02):
        return False
    back_and_forth = params.get('minBackAndForth')
    if back_and_forth is not None and path / max(math.dist(seen[0], seen[-1]), 1e-6) < back_and_forth:
        return False
    return True


def not_held(params, frame, ratio):
    if not frame.grips:
        return None
    return not any(is_held(b, frame.grips, ratio) for obj in params['objects'] for b in frame.boxes(obj))


def seen(params, frame):
    """Any of the objects is detected in this frame. Never unknown: not detected means not seen."""
    return any(frame.boxes(obj) for obj in params['objects'])


def not_seen(params, frame):
    """None of the objects is detected: with a long debounce, a part that left the table and stays gone."""
    return not seen(params, frame)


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


def occluded(frames, objects, ratio=OCCLUSION_REACH, max_age=None):
    """Per frame: True when none of `objects` is detected but a hand is where one of them was last seen.

    After EricPomerantz/SOP (scene/builder.py, commit 3f004fd): a hand over the
    spot means the object is hidden, not gone; no hand and no object stays unknown.
    max_age: how many frames back a last sighting still counts.
    """
    last, out = {}, []
    for i, frame in enumerate(frames):
        hidden = False
        for obj in objects:
            found = frame.boxes(obj)
            if found:
                last[obj] = (i, found)
            elif frame.grips and obj in last and (max_age is None or i - last[obj][0] <= max_age):
                hidden = hidden or any(is_held(box, frame.grips, ratio) for box in last[obj][1])
        out.append(hidden)
    return out


def hold_occluded(states, hidden, max_hold):
    """Unknown frames flagged hidden keep the last known state, for at most max_hold frames in a row.

    A plain unknown frame (nothing seen) ends the hold: what was known before it no longer carries over.
    """
    out, last, held = [], None, 0
    for state, is_hidden in zip(states, hidden):
        if state is not None:
            last, held = state, 0
            out.append(state)
        elif is_hidden and last is not None and held < max_hold:
            held += 1
            out.append(last)
        else:
            last = None if not is_hidden else last
            out.append(None)
    return out


def vote(states, window):
    """Majority of the known states among the last `window` frames (this one included).

    After the rolling vote of Wang, Liu & Hsu (IJAMT 2026): a single flickering
    frame no longer breaks a debounce streak. Uses only past frames, so it works
    online; onsets and ends move later by about half a window. A tie keeps the
    previous output; a window with no known frame is unknown.
    """
    out, previous = [], None
    for i in range(len(states)):
        recent = [s for s in states[max(0, i - window + 1):i + 1] if s is not None]
        yes, no = recent.count(True), recent.count(False)
        current = None if not recent else True if yes > no else False if no > yes else previous
        out.append(current)
        previous = current
    return out


def runs(times, states, debounce, max_unknown=None, exit_debounce=None, require_exit=True):
    """Debounced inside-runs over three-valued states.

    Unknown frames neither enter nor leave, and they interrupt a debounce
    streak: "consecutive" means consecutive in time. A run is complete only
    if the object was seen outside before entering and seen leaving afterwards.
    With max_unknown, more than that many unknown frames in a row close the
    run at its last confirmed frame, without an observed exit.
    exit_debounce: frames needed to leave (default: debounce), so entering
    can be quick and leaving slow, or the other way round.
    require_exit=False: complete needs only the observed entry, for results
    that persist once reached (a part installed stays installed).
    Returns (start_index, end_index_exclusive, complete).
    """
    exit_debounce = debounce if exit_debounce is None else exit_debounce
    out, inside, start, seen_outside, streak_in, streak_out = [], False, None, False, [], []
    unknown, last_true = 0, None
    for i, state in enumerate(states):
        if state is None:
            streak_in, streak_out = [], []
            unknown += 1
            if inside and max_unknown is not None and unknown > max_unknown:
                out.append((start, last_true + 1, False if require_exit else entered_after_outside))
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
                if len(streak_out) >= exit_debounce:
                    out.append((start, streak_out[0], entered_after_outside))
                    inside, streak_in, seen_outside = False, [], True
    if inside:
        out.append((start, len(states), False if require_exit else entered_after_outside))
    return out


def refine_runs(times, spans, step, merge_gap_s=None, min_run_s=None):
    """Merge runs of one check that are at most merge_gap_s apart, then drop runs shorter than min_run_s.

    spans are runs() output. A merged run is complete only if every piece was;
    durations end at the frame after the last one inside (or one step past the
    last frame). Either setting None leaves that step out.
    """
    end_of = lambda j: times[j] if j < len(times) else times[-1] + step  # noqa: E731
    out = []
    for a, b, complete in spans:
        if out and merge_gap_s is not None and times[a] - end_of(out[-1][1]) <= merge_gap_s + 1e-9:
            out[-1] = (out[-1][0], b, out[-1][2] and complete)
        else:
            out.append((a, b, complete))
    if min_run_s is not None:
        out = [(a, b, c) for a, b, c in out if end_of(b) - times[a] >= min_run_s - 1e-9]
    return out
