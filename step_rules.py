"""Config-driven "what is in the hand" step candidates from detections + MediaPipe hands.

Each rule names objects that must be held (a hand's grip point on or near the
object box), objects that must not be held, and optionally objects the held
tool must touch. Per frame a rule is True / False / None (needed object or
hands not detected); occurrences need the debounced in/out process from
step6_atoms.runs. All output is candidate-level evidence.
"""
import argparse
import json
from pathlib import Path

from hand_facts import box_distance, frame_hands, grip_point
from project_config import ROOT
from sop_analysis import Event, write_events
from step6_atoms import intersects, overlap_area, runs


def boxes(predictions, names):
    return [p['bbox_xyxy'] for p in predictions if p['class_name'] in names]


def held(box, grips, ratio):
    diagonal = ((box[2] - box[0]) ** 2 + (box[3] - box[1]) ** 2) ** .5
    return any(box_distance(g, box) <= ratio * diagonal for g in grips)


def rule_fact(rule, predictions, grips, ratio):
    """True / False / None for one rule in one frame."""
    if not grips:
        return None
    tools = []
    if rule.get('heldAny'):
        present = boxes(predictions, rule['heldAny'])
        if not present:
            return None
        if not any(held(b, grips, ratio) for b in present):
            return False
    for name in rule.get('held', []):
        candidates = boxes(predictions, [name])
        if not candidates:
            return None
        found = [b for b in candidates if held(b, grips, ratio)]
        if not found:
            return False
        tools += found
    for name in rule.get('notHeld', []):
        if any(held(b, grips, ratio) for b in boxes(predictions, [name])):
            return False
    if rule.get('touches'):
        # Contact is judged from touchFrom (e.g. the wrench head) when given, else from the held tools.
        sources = boxes(predictions, rule['touchFrom']) if rule.get('touchFrom') else tools
        targets = boxes(predictions, rule['touches'])
        if not targets or not sources:
            return None
        return any(intersects(t, g) for t in sources for g in targets)
    return True


def touch_area(rule, predictions):
    """Largest overlap between the held tool and this rule's targets (for exclusive groups)."""
    tools = boxes(predictions, rule['touchFrom']) if rule.get('touchFrom') else boxes(predictions, rule.get('held', []))
    return max((overlap_area(t, g) for t in tools for g in boxes(predictions, rule.get('touches', []))), default=0)


def detect(frames, hand_records, config, source_video, size):
    frames = sorted(frames, key=lambda f: f['source_time_s'])
    times = [f['source_time_s'] for f in frames]
    step = min((b - a for a, b in zip(times, times[1:]) if b > a), default=0.1)
    ratio, debounce = config['maxGripDistanceRatio'], config['debounceFrames']
    grips = []
    for t in times:
        record = hand_records.get(round(t, 3))
        grips.append([grip_point(h) for h in frame_hands(record, *size)] if record else [])
    facts = {id(rule): [rule_fact(rule, f['predictions'], g, ratio) for f, g in zip(frames, grips)]
             for rule in config['rules']}
    # Rules sharing an exclusiveGroup (e.g. tightening a coupling vs the indicator) cannot both
    # hold in one frame: the one whose target overlaps the tool most wins.
    groups = {}
    for rule in config['rules']:
        if rule.get('exclusiveGroup'):
            groups.setdefault(rule['exclusiveGroup'], []).append(rule)
    for members in groups.values():
        for i, f in enumerate(frames):
            active = [r for r in members if facts[id(r)][i]]
            if len(active) > 1:
                winner = max(active, key=lambda r: touch_area(r, f['predictions']))
                for r in active:
                    if r is not winner:
                        facts[id(r)][i] = False
    events = []
    for rule in config['rules']:
        states = facts[id(rule)]
        for a, b, complete in runs(times, states, debounce, config.get('maxUnknownFrames')):
            end = times[b] if b < len(times) else times[-1] + step
            events.append(Event(source_video, times[a], end, rule['label'], None, 'candidate', rule.get('target'),
                                None, True if complete else None))
    return sorted(events, key=lambda e: (e.start_s, e.label))


def main():
    parser = argparse.ArgumentParser(description='按“手里拿着什么”生成各工步候选事件')
    parser.add_argument('--facts', type=Path, required=True, help='extract_video_facts.py 输出目录')
    parser.add_argument('--config', type=Path, default=ROOT / 'config/step_rules_oil_tank.v1.json')
    parser.add_argument('--video', required=True, help='写入事件表的 source_video')
    parser.add_argument('--extra-detections', type=Path, action='append', default=[],
                        help='按时间合并的其他检测结果（如扳头检测器），可重复')
    parser.add_argument('--size', type=int, nargs=2, default=[544, 960])
    parser.add_argument('--output', type=Path, required=True, help='输出 events.csv')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8'))
    read = lambda name: [json.loads(l) for l in (args.facts / name).read_text(encoding='utf-8').splitlines() if l.strip()]
    hands = {round(r['source_time_s'], 3): r for r in read('hands.jsonl')}
    frames = read('detections.jsonl')
    for extra in args.extra_detections:
        merged = {round(r['source_time_s'], 3): r['predictions'] for r in map(json.loads, extra.read_text(
            encoding='utf-8').splitlines()) if r}
        for frame in frames:
            frame['predictions'] = frame['predictions'] + merged.get(round(frame['source_time_s'], 3), [])
    events = detect(frames, hands, config, args.video, tuple(args.size))
    write_events(args.output, events)
    print(f'候选事件 {len(events)} 个：{args.output.resolve()}')


if __name__ == '__main__':
    main()
