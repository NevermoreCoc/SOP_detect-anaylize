"""Rule-based step-6 candidate evidence (dip / mark) from per-frame object detections.

Facts are three-valued per frame (True / False / None when an object is not
detected). An occurrence needs a complete observed process: outside, enter,
stay, leave. No minimum seconds: only a frame-count debounce against single
frame jitter, so operator speed does not matter. Output is candidate-level
evidence; it never completes a step before independent evaluation.
No computer-vision dependencies: reads saved detections.jsonl.
"""
import argparse
import json
import math
from pathlib import Path

from hand_facts import frame_hands, grip_point, holding_hand, pen_ends
from pen_keypoints import tip_in_region, tip_on_box
from project_config import ROOT
from sop_analysis import Event, write_events


def load_rules(path):
    rules = json.loads(Path(path).read_text(encoding='utf-8'))
    if rules.get('schemaVersion') != 'sop.step6_atom_rules.v1':
        raise ValueError('不支持的工步6规则格式')
    if type(rules.get('debounceFrames')) is not int or rules['debounceFrames'] < 1:
        raise ValueError('debounceFrames 必须为正整数')
    if rules['dip']['region'] not in ('can_upper_half', 'can_box'):
        raise ValueError('不支持的蘸漆区域')
    if rules['identity']['rule'] != 'nearer_to_indicator':
        raise ValueError('不支持的接头身份规则')
    if rules.get('evidence', 'pen_box') not in ('pen_box', 'pen_tip'):
        raise ValueError('evidence 只能是 pen_box 或 pen_tip')
    return rules


def best(predictions, name):
    found = [p for p in predictions if p['class_name'] == name]
    return max(found, key=lambda p: p['confidence'])['bbox_xyxy'] if found else None


def intersects(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def overlap_area(a, b):
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def center(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def dip_fact(predictions, rules):
    """True: pen box reaches the required can region; None: pen or can not detected."""
    pen, can = best(predictions, rules['classes']['pen']), best(predictions, rules['classes']['can'])
    if pen is None or can is None:
        return None
    region = can if rules['dip']['region'] == 'can_box' else [can[0], can[1], can[2], (can[1] + can[3]) / 2]
    if not intersects(pen, region):
        return False
    minimum = rules['dip'].get('minOverlapOfCan')
    if minimum is not None:
        return overlap_area(pen, can) / ((can[2] - can[0]) * (can[3] - can[1])) >= minimum
    return True


def mouth_region(predictions, rules):
    can = best(predictions, rules['classes']['can'])
    if can is None:
        return None
    return can if rules['dip']['region'] == 'can_box' else [can[0], can[1], can[2], (can[1] + can[3]) / 2]


def dip_fact_tip(predictions, pen, rules):
    """Keypoint version: the pen's tip is hidden at a point inside the can mouth.

    The hidden tip is clicked where the pen enters the can, i.e. on the rim,
    which coincides with the can box's top edge; the region extends upward by
    a fraction of the can height so rim points are not judged outside.
    """
    region = mouth_region(predictions, rules)
    if region is None:
        return None
    margin = rules['keypoints'].get('rimMarginRatio', 0) * (region[3] - region[1]) * (
        2 if rules['dip']['region'] == 'can_upper_half' else 1)
    region = [region[0], region[1] - margin, region[2], region[3]]
    return tip_in_region(pen, region, rules['keypoints']['minBoxConfidence'])


def mark_fact_tip(predictions, pen, rules):
    """Keypoint version of mark_fact: the tip point lies on a coupling or the indicator."""
    minimum = rules['keypoints']['minBoxConfidence']
    if pen is None or pen['box_conf'] < minimum:
        return None, None, None
    couplings = [p['bbox_xyxy'] for p in predictions if p['class_name'] in rules['classes']['couplings']
                 and tip_on_box(pen, p['bbox_xyxy'], minimum)]
    indicator = best(predictions, rules['classes']['indicator'])
    on_indicator = indicator is not None and tip_on_box(pen, indicator, minimum)
    if couplings and on_indicator:
        return None, None, None
    if on_indicator:
        return True, 'indicator', 'indicator'
    if couplings:
        identity = next((name for box, name in coupling_identities(predictions, rules) if box == couplings[0]), None)
        return True, 'coupling', identity if len(couplings) == 1 else None
    return False, None, None


def coupling_identities(predictions, rules):
    """Map visible coupling boxes to physical identities; empty unless decidable.

    Decidable only when the indicator and two couplings are in the same frame:
    the coupling nearer the indicator is the configured 'nearer' identity.
    """
    indicator = best(predictions, rules['classes']['indicator'])
    couplings = sorted((p for p in predictions if p['class_name'] in rules['classes']['couplings']),
                       key=lambda p: p['confidence'], reverse=True)[:2]
    if indicator is None or len(couplings) < 2:
        return []
    ic = center(indicator)
    a, b = sorted(couplings, key=lambda p: math.dist(center(p['bbox_xyxy']), ic))
    if math.isclose(math.dist(center(a['bbox_xyxy']), ic), math.dist(center(b['bbox_xyxy']), ic)):
        return []
    rule = rules['identity']
    return [(a['bbox_xyxy'], rule['nearer']), (b['bbox_xyxy'], rule['farther'])]


def mark_fact(predictions, rules):
    """(state, kind, identity): which target the pen box touches this frame.

    state None when the pen is not detected or it touches several target kinds.
    """
    pen = best(predictions, rules['classes']['pen'])
    if pen is None:
        return None, None, None
    couplings = [p['bbox_xyxy'] for p in predictions if p['class_name'] in rules['classes']['couplings']
                 and intersects(pen, p['bbox_xyxy'])]
    indicator = best(predictions, rules['classes']['indicator'])
    on_indicator = indicator is not None and intersects(pen, indicator)
    if couplings and on_indicator:
        return None, None, None
    if on_indicator:
        return True, 'indicator', 'indicator'
    if couplings:
        if len(couplings) > 1:
            return True, 'coupling', None
        identity = next((name for box, name in coupling_identities(predictions, rules) if box == couplings[0]), None)
        return True, 'coupling', identity
    return False, None, None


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


def hand_fact(predictions, hand_record, rules, size):
    """Pen-holding hand facts (output only; not used for dip/mark decisions yet)."""
    if hand_record is None:
        return {'hands': None}
    hands = frame_hands(hand_record, *size)
    pen = best(predictions, rules['classes']['pen'])
    held = holding_hand(pen, hands, rules['hands']['maxGripDistanceRatio']) if hands else None
    fact = {'hands': len(hands), 'pen_held': None if pen is None or not hands else held is not None}
    if held is not None:
        grip = grip_point(hands[held])
        tail, _ = pen_ends(pen, grip)
        fact.update(grip=[round(v, 1) for v in grip], pen_tail=[round(v, 1) for v in tail])
    return fact


def detect(frames, rules, source_video, start_s=None, end_s=None, hand_records=None, size=(544, 960),
           pen_keypoints=None):
    frames = [f for f in frames if (start_s is None or f['source_time_s'] >= start_s)
              and (end_s is None or f['source_time_s'] < end_s)]
    frames.sort(key=lambda f: f['source_time_s'])
    times = [f['source_time_s'] for f in frames]
    step = min((b - a for a, b in zip(times, times[1:]) if b > a), default=0.1)
    end_of = lambda j: times[j] if j < len(times) else times[-1] + step
    debounce = rules['debounceFrames']
    labels = rules['labels']
    events, facts = [], []
    if rules.get('evidence', 'pen_box') == 'pen_tip':
        if pen_keypoints is None:
            raise ValueError('evidence=pen_tip 需要 --pen-keypoints')
        # A frame without a keypoint prediction is unknown, never "outside".
        known = [round(t, 3) in pen_keypoints for t in times]
        pens = [pen_keypoints[round(t, 3)]['pen'] if k else None for t, k in zip(times, known)]
        dips = [dip_fact_tip(f['predictions'], pen, rules) if k else None for f, pen, k in zip(frames, pens, known)]
        marks = [mark_fact_tip(f['predictions'], pen, rules) if k else (None, None, None)
                 for f, pen, k in zip(frames, pens, known)]
    else:
        dips = [dip_fact(f['predictions'], rules) for f in frames]
        marks = [mark_fact(f['predictions'], rules) for f in frames]
    hand_records = hand_records or {}
    for f, t, d, m in zip(frames, times, dips, marks):
        facts.append({'time_s': t, 'pen_in_can_region': d, 'pen_on_target': m[0], 'target_kind': m[1],
                      'target_identity': m[2],
                      **hand_fact(f['predictions'], hand_records.get(round(t, 3)), rules, size)})
    count = 0
    for a, b, complete in runs(times, dips, debounce):
        if complete:
            count += 1
        events.append(Event(source_video, times[a], end_of(b), labels['dip'], None, 'candidate', None,
                            count if complete else None, True if complete else None))
    for kind, label in (('coupling', labels['markCoupling']), ('indicator', labels['markIndicator'])):
        states = [m[0] if m[0] is None else (m[0] and m[1] == kind) for m in marks]
        for a, b, complete in runs(times, states, debounce):
            names = {marks[i][2] for i in range(a, min(b, len(marks))) if marks[i][1] == kind}
            known = names - {None}
            target = next(iter(known)) if len(known) == 1 else None
            # Marking is framework-only for now: never claims completion.
            events.append(Event(source_video, times[a], end_of(b), label, None, 'candidate', target, None, None))
    events.sort(key=lambda e: (e.start_s, e.label))
    return events, facts


def main():
    parser = argparse.ArgumentParser(description='由逐帧物体检测生成工步6蘸漆／标记候选事件（规则式，候选等级）')
    parser.add_argument('--detections', type=Path, required=True, help='detections.jsonl（每行一帧）')
    parser.add_argument('--video', required=True, help='写入事件表的 source_video，须与真值事件表一致')
    parser.add_argument('--rules', type=Path, default=ROOT / 'config/step6_atom_rules.v1.json')
    parser.add_argument('--hands', type=Path, help='extract_hand_landmarks.py 输出的 hands.jsonl（可选）')
    parser.add_argument('--evidence', choices=['pen_box', 'pen_tip'], help='覆盖规则配置中的 evidence，用于对比')
    parser.add_argument('--pen-keypoints', type=Path, help='train_pen_keypoints.py predict 输出（evidence=pen_tip 时必需）')
    parser.add_argument('--size', type=int, nargs=2, default=[544, 960], metavar=('W', 'H'), help='视频画面宽高')
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    try:
        rules = load_rules(args.rules)
        if args.evidence:
            rules['evidence'] = args.evidence
        frames = [json.loads(line) for line in args.detections.read_text(encoding='utf-8').splitlines() if line.strip()]
        hand_records = None
        if args.hands:
            hand_records = {round(r['source_time_s'], 3): r for r in map(json.loads, args.hands.read_text(
                encoding='utf-8').splitlines()) if r}
        pen_keypoints = None
        if args.pen_keypoints:
            pen_keypoints = {round(r['source_time_s'], 3): r for r in map(json.loads, args.pen_keypoints.read_text(
                encoding='utf-8').splitlines()) if r}
        events, facts = detect(frames, rules, args.video, args.start, args.end, hand_records, tuple(args.size),
                               pen_keypoints)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    args.output.mkdir(parents=True, exist_ok=True)
    write_events(args.output / 'events.csv', events)
    (args.output / 'facts.jsonl').write_text(''.join(json.dumps(f, ensure_ascii=False) + '\n' for f in facts),
                                             encoding='utf-8', newline='\n')
    print(f'候选事件 {len(events)} 个：{(args.output / "events.csv").resolve()}')


if __name__ == '__main__':
    main()
