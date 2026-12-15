"""Rule-based step recognition from wrist positions (no LSTM, no CV imports).

Example rule: right hand stays in region "bin" for >= 0.3 s -> label 1.
Evidence rules match the rest of the project: a missing hand is never treated as
"not in the region", and a too-short stay cut off by missing evidence is unknown,
not "did not happen".
"""
import csv
import math
from pathlib import Path

from app.video.regions import HANDS, hand_regions
from app.analysis.sop_analysis import Event

RULE_HANDS = ('left', 'right', 'any', 'both')
OVERLAP_POLICIES = ('unknown', 'rule_order')
EPS = 1e-6


def validate_rules(config, idle_label=None):
    ids = {region['id'] for region in config['regions']}
    rules = config.get('rules')
    if not isinstance(rules, list) or not rules:
        raise ValueError('至少需要一条区域规则。')
    for idx, rule in enumerate(rules, 1):
        if type(rule.get('label')) is not int or rule['label'] < 0:
            raise ValueError(f'规则 {idx}: label 必须是非负整数')
        if rule['label'] == idle_label:
            raise ValueError(f'规则 {idx}: 不能把规则映射到背景标签 {idle_label}')
        if rule.get('hand') not in RULE_HANDS:
            raise ValueError(f'规则 {idx}: hand 必须是 {RULE_HANDS} 之一')
        if rule.get('region') not in ids:
            raise ValueError(f'规则 {idx}: 区域 {rule.get("region")!r} 未定义')
        dwell = rule.get('min_dwell_s')
        if not isinstance(dwell, (int, float)) or not math.isfinite(dwell) or dwell < 0:
            raise ValueError(f'规则 {idx}: min_dwell_s（最短停留秒数）未填写或无效')
    if config.get('overlap_policy', 'unknown') not in OVERLAP_POLICIES:
        raise ValueError(f'overlap_policy 必须是 {OVERLAP_POLICIES} 之一')
    dropout = config.get('max_dropout_s')
    if dropout is not None and (not isinstance(dropout, (int, float)) or not math.isfinite(dropout) or dropout < 0):
        raise ValueError('max_dropout_s 必须为非负秒数或 null（不补齐）')
    return rules


def _contiguous(frames, a, b):
    return frames[b]['frame_idx'] == frames[a]['frame_idx'] + 1


def bridge_dropouts(frames, members, max_dropout_s):
    """Fill short runs of a missing hand when the same regions hold before and after.

    Off unless max_dropout_s is set; bridged frames are an explicit assumption.
    """
    if not max_dropout_s:
        return members
    fps = frames[0]['fps']
    members = [dict(item) for item in members]
    for hand in HANDS:
        idx = 0
        while idx < len(frames):
            if members[idx][hand] is not None:
                idx += 1
                continue
            end = idx
            while end + 1 < len(frames) and members[end + 1][hand] is None and _contiguous(frames, end, end + 1):
                end += 1
            before, after = idx - 1, end + 1
            if (before >= 0 and after < len(frames) and _contiguous(frames, before, idx)
                    and _contiguous(frames, end, after) and members[before][hand] is not None
                    and members[before][hand] == members[after][hand]
                    and (end - idx + 1) / fps <= max_dropout_s + EPS):
                for fill in range(idx, end + 1):
                    members[fill][hand] = members[before][hand]
            idx = end + 1
    return members


def hand_memberships(frames, config):
    members = [hand_regions(frame, config['regions']) for frame in frames]
    return bridge_dropouts(frames, members, config.get('max_dropout_s'))


def rule_value(rule, member):
    """True / False / None (cannot tell because a needed hand is missing)."""
    region = rule['region']
    if rule['hand'] in HANDS:
        found = member[rule['hand']]
        return None if found is None else region in found
    values = [None if member[hand] is None else region in member[hand] for hand in HANDS]
    if rule['hand'] == 'any':
        return True if True in values else (None if None in values else False)
    return False if False in values else (None if None in values else True)


def _runs(frames, flags):
    """Maximal runs of True over contiguous frame indices: [(first, last), ...]."""
    runs, start = [], None
    for idx, flag in enumerate(flags):
        if flag and start is not None and not _contiguous(frames, idx - 1, idx):
            runs.append((start, idx - 1))
            start = None
        if flag and start is None:
            start = idx
        if not flag and start is not None:
            runs.append((start, idx - 1))
            start = None
    if start is not None:
        runs.append((start, len(flags) - 1))
    return runs


def _neighbour_missing(frames, values, idx, step, total_frames):
    """Whether the run edge at idx borders missing evidence (no hand, or no frame)."""
    other = idx + step
    frame_idx = frames[idx]['frame_idx']
    if step < 0 and frame_idx == 0:
        return False
    if step > 0 and total_frames is not None and frame_idx == total_frames - 1:
        return False
    if not 0 <= other < len(frames) or not _contiguous(frames, min(idx, other), max(idx, other)):
        return True
    return values[other] is None


def recognize(frames, config, idle_label, total_frames=None):
    """Per-frame (label, status) from region rules.

    status: 'rule' (label is a step, or idle with all needed hands visible),
    'no_hand' (no hand visible), or 'unknown' (missing hand, conflict, or a stay
    too short only because evidence was cut off).
    """
    rules = validate_rules(config, idle_label)
    fps = frames[0]['fps']
    members = hand_memberships(frames, config)
    values = [[rule_value(rule, member) for member in members] for rule in rules]
    fired = [[False] * len(frames) for _ in rules]
    inconclusive = [False] * len(frames)
    for r, rule in enumerate(rules):
        for first, last in _runs(frames, [value is True for value in values[r]]):
            duration = (frames[last]['frame_idx'] + 1 - frames[first]['frame_idx']) / fps
            if duration >= rule['min_dwell_s'] - EPS:
                for idx in range(first, last + 1):
                    fired[r][idx] = True
            elif (_neighbour_missing(frames, values[r], first, -1, total_frames)
                  or _neighbour_missing(frames, values[r], last, 1, total_frames)):
                for idx in range(first, last + 1):
                    inconclusive[idx] = True
    policy = config.get('overlap_policy', 'unknown')
    states = []
    for idx, member in enumerate(members):
        labels = [rule['label'] for r, rule in enumerate(rules) if fired[r][idx]]
        if labels and (len(set(labels)) == 1 or policy == 'rule_order'):
            states.append((labels[0], 'rule'))
        elif labels or inconclusive[idx]:
            states.append((None, 'unknown'))
        elif all(member[hand] is None for hand in HANDS):
            states.append((None, 'no_hand'))
        elif any(values[r][idx] is None for r in range(len(rules))):
            states.append((None, 'unknown'))
        else:
            states.append((idle_label, 'rule'))
    return states


def frames_to_events(frames, states):
    """Each frame covers [idx/fps, (idx+1)/fps); missing frames stay uncovered."""
    events = []
    fps = frames[0]['fps']
    for idx, (frame, (label, status)) in enumerate(zip(frames, states)):
        start, end = frame['frame_idx'] / fps, (frame['frame_idx'] + 1) / fps
        previous = events[-1] if events else None
        if (previous is not None and previous.label == label and previous.status == status
                and _contiguous(frames, idx - 1, idx)):
            events[-1] = Event(previous.source_video, previous.start_s, end, label, None, status)
        else:
            events.append(Event(frame['source_video'], start, end, label, None, status))
    return events


def dwell_intervals(frames, members):
    """Every stay of each hand in each region: hand, region, start_s, end_s, duration_s."""
    fps = frames[0]['fps']
    region_ids = sorted({rid for member in members for hand in HANDS for rid in (member[hand] or ())})
    rows = []
    for hand in HANDS:
        for region in region_ids:
            flags = [member[hand] is not None and region in member[hand] for member in members]
            for first, last in _runs(frames, flags):
                start, end = frames[first]['frame_idx'] / fps, (frames[last]['frame_idx'] + 1) / fps
                rows.append({'hand': hand, 'region': region, 'start_s': start, 'end_s': end,
                             'duration_s': round(end - start, 6)})
    return sorted(rows, key=lambda row: (row['start_s'], row['hand'], row['region']))


def write_dwell(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['hand', 'region', 'start_s', 'end_s', 'duration_s'])
        writer.writeheader()
        writer.writerows(rows)
