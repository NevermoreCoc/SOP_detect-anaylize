"""Split a continuous video into SOP cycles and summarize per-cycle results.

Start/end triggers (configured in sop.json -> "cycle"):
  {"type": "step_start",   "label": 1}                   a trusted step segment begins
  {"type": "step_end",     "label": 3}                   a trusted step segment ends
  {"type": "region_enter", "hand": "right", "region": "bin", "min_dwell_s": 0.3}
  {"type": "region_exit",  "hand": "any",   "region": "output"}
A missing end trigger, unassigned time containing steps, or an end trigger with
no start are all reported for review rather than silently dropped.
No computer-vision imports.
"""
import csv
import json
import math
from pathlib import Path

from app.video.region_rules import RULE_HANDS, hand_memberships, rule_value
from app.analysis.sop_analysis import analyze_cycle, write_report

TRIGGER_TYPES = ('step_start', 'step_end', 'region_enter', 'region_exit', 'requirements_complete')
EPS = 1e-6


def validate_trigger(trigger, step_labels=None, region_ids=None, name='trigger'):
    if not isinstance(trigger, dict) or trigger.get('type') not in TRIGGER_TYPES:
        raise ValueError(f'{name}.type 必须是 {TRIGGER_TYPES} 之一')
    if trigger['type'] == 'requirements_complete':
        if name == 'cycle.start_trigger':
            raise ValueError('requirements_complete 只能用于结束触发')
        return trigger
    if trigger['type'].startswith('step_'):
        if type(trigger.get('label')) is not int:
            raise ValueError(f'{name}: 需要整数 label')
        if step_labels is not None and trigger['label'] not in step_labels:
            raise ValueError(f'{name}: 标签 {trigger["label"]} 不是 SOP 步骤')
    else:
        if trigger.get('hand') not in RULE_HANDS:
            raise ValueError(f'{name}: hand 必须是 {RULE_HANDS} 之一')
        if region_ids is not None and trigger.get('region') not in region_ids:
            raise ValueError(f'{name}: 区域 {trigger.get("region")!r} 未定义')
        dwell = trigger.get('min_dwell_s', 0)
        if not isinstance(dwell, (int, float)) or not math.isfinite(dwell) or dwell < 0:
            raise ValueError(f'{name}: min_dwell_s 必须为非负秒数')
    return trigger


def cycle_triggers(config, region_ids=None):
    """(start_trigger, end_trigger or None) from app.json; None end = cycle ends at next start."""
    cycle = config.get('cycle') or {}
    if cycle.get('mode') != 'auto':
        raise ValueError('SOP 配置 cycle.mode 不是 "auto"；请填写开始/结束触发条件，或使用手动时间段。')
    labels = {step['label'] for step in config['steps']}
    start = validate_trigger(cycle.get('start_trigger'), labels, region_ids, 'cycle.start_trigger')
    end = cycle.get('end_trigger')
    if end is not None:
        validate_trigger(end, labels, region_ids, 'cycle.end_trigger')
    return start, end


def needs_tracks(*triggers):
    return any(trigger and trigger['type'].startswith('region_') for trigger in triggers)


def trusted(event, threshold):
    return event.status in ('manual', 'rule') or (
        event.status == 'predicted' and event.confidence is not None and event.confidence >= threshold)


def step_runs(events, label, threshold):
    """Trusted occurrences of one label; touching chunks are one occurrence."""
    runs = []
    for event in sorted(events, key=lambda item: item.start_s):
        if event.label != label or not trusted(event, threshold):
            continue
        if runs and abs(runs[-1][1] - event.start_s) <= EPS:
            runs[-1] = (runs[-1][0], event.end_s)
        else:
            runs.append((event.start_s, event.end_s))
    return runs


def region_stays(frames, values, min_dwell_s=0):
    """Observed stays in a region as (start_s, end_s, entered, exited).

    values are True/False/None per frame. Missing evidence (None, or a frame gap)
    neither ends nor starts a stay. Stays shorter than min_dwell_s count as outside.
    entered/exited are True only when "outside" was actually observed before/after.
    """
    fps = frames[0]['fps']
    groups = []  # [value, first_pos, last_pos]
    for pos, value in enumerate(values):
        if value is None:
            continue
        if groups and groups[-1][0] == value:
            groups[-1][2] = pos
        else:
            groups.append([value, pos, pos])

    def seconds(group):
        return frames[group[1]]['frame_idx'] / fps, (frames[group[2]]['frame_idx'] + 1) / fps

    for group in groups:
        start, end = seconds(group)
        if group[0] and end - start < min_dwell_s - EPS:
            group[0] = False
    merged = []
    for group in groups:
        if merged and merged[-1][0] == group[0]:
            merged[-1][2] = group[2]
        else:
            merged.append(list(group))
    stays = []
    for idx, group in enumerate(merged):
        if group[0]:
            start, end = seconds(group)
            stays.append((start, end, idx > 0, idx + 1 < len(merged)))
    return stays


def trigger_times(trigger, events=(), threshold=0.7, frames=None, region_config=None):
    if trigger['type'] == 'requirements_complete':
        raise ValueError('全部完成触发需要轮次开始时间，请使用 requirement_end_times')
    if trigger['type'] == 'step_start':
        return [start for start, _ in step_runs(events, trigger['label'], threshold)]
    if trigger['type'] == 'step_end':
        return [end for _, end in step_runs(events, trigger['label'], threshold)]
    if not frames or region_config is None:
        raise ValueError('区域触发条件需要手腕轨迹（hand_tracks.csv）和区域配置。')
    members = hand_memberships(frames, region_config)
    values = [rule_value(trigger, member) for member in members]
    stays = region_stays(frames, values, trigger.get('min_dwell_s', 0))
    if trigger['type'] == 'region_enter':
        return [start for start, _, entered, _ in stays if entered]
    return [end for _, end, _, exited in stays if exited]


def requirement_end_times(events, config, starts, video_end_s):
    """Find the earliest fully evidenced completion within each bounded cycle.

    The cycle ends once every required action has been performed with explicit
    completion evidence (all targets, counts). Order violations or unobserved
    gaps do not hide the boundary; they still make that cycle FAIL or
    INDETERMINATE. A fixed last action is not required.
    """
    starts = sorted(starts)
    sources = {event.source_video for event in events}
    if len(sources) != 1:
        raise ValueError('全部完成触发需要同一视频的事件表')
    source = next(iter(sources))
    ends = []
    for index, start in enumerate(starts):
        limit = starts[index + 1] if index + 1 < len(starts) else video_end_s
        candidates = sorted({event.end_s for event in events if start < event.end_s <= limit
                             and event.completed is True})
        for end in candidates:
            result = analyze_cycle(events, config, source, start, end)
            if result['all_required_performed']:
                ends.append(end)
                break
    return ends


def segment_cycles(starts, ends, video_end_s):
    """Pair each start with the first end after it, before the next start.

    ends=None: a cycle runs from one start to the next. Returns (cycles, orphan_ends).
    """
    starts = sorted(starts)
    cycles, used = [], set()
    for idx, start in enumerate(starts):
        next_start = starts[idx + 1] if idx + 1 < len(starts) else None
        if ends is None:
            end = next_start
        else:
            end = next((t for t in sorted(ends) if t > start + EPS
                        and (next_start is None or t <= next_start + EPS)), None)
            if end is not None:
                used.add(end)
        complete = end is not None
        end = end if complete else (next_start if next_start is not None else video_end_s)
        if end > start + EPS:
            cycles.append({'start_s': start, 'end_s': end, 'complete': complete})
    orphans = [] if ends is None else [t for t in sorted(ends) if t not in used]
    return cycles, orphans


def read_manual_cycles(path):
    """CSV with columns cycle, start_s, end_s (seconds or m:s)."""
    from app.video.timetable_annotation import parse_time
    cycles = []
    with Path(path).open(newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        if not {'start_s', 'end_s'}.issubset(reader.fieldnames or []):
            raise ValueError('手动轮次表需要列 cycle, start_s, end_s')
        for line, row in enumerate(reader, 2):
            try:
                start, end = parse_time(row['start_s']), parse_time(row['end_s'])
            except ValueError as error:
                raise ValueError(f'轮次表第 {line} 行: {error}') from error
            if end <= start:
                raise ValueError(f'轮次表第 {line} 行: end_s 必须大于 start_s')
            cycles.append({'start_s': start, 'end_s': end, 'complete': True, 'name': (row.get('cycle') or '').strip()})
    cycles.sort(key=lambda item: item['start_s'])
    for previous, current in zip(cycles, cycles[1:]):
        if current['start_s'] < previous['end_s'] - EPS:
            raise ValueError('手动轮次的时间段不能重叠。')
    if not cycles:
        raise ValueError('手动轮次表为空。')
    return cycles


def unassigned_spans(cycles, video_start_s, video_end_s, events, config):
    """Time outside every cycle, with any trusted steps seen there (possible missed cycle)."""
    idle = config.get('idle_label', 0)
    threshold = config.get('confidence_threshold', 0.7)
    spans, cursor = [], video_start_s
    for cycle in cycles + [{'start_s': video_end_s, 'end_s': video_end_s}]:
        if cycle['start_s'] > cursor + EPS:
            seen = sorted({event.label for event in events
                           if event.start_s < cycle['start_s'] and event.end_s > cursor
                           and trusted(event, threshold) and event.label not in (None, idle)})
            spans.append({'start_s': cursor, 'end_s': cycle['start_s'], 'steps_seen': seen})
        cursor = max(cursor, cycle['end_s'])
    return spans


def analyze_cycles(events, config, source_video, cycles, mode, triggers=None, orphan_ends=(), evidence=None):
    events = [event for event in events if event.source_video == source_video]
    if not events:
        raise ValueError(f'事件表中没有视频 {source_video} 的记录。')
    video_start = min(event.start_s for event in events)
    video_end = max(event.end_s for event in events)
    results = []
    for idx, cycle in enumerate(cycles, 1):
        result = analyze_cycle(events, config, source_video, cycle['start_s'], cycle['end_s'], evidence)
        result['cycle_index'] = idx
        result['cycle_name'] = cycle.get('name') or str(idx)
        result['cycle_complete'] = cycle['complete']
        if not cycle['complete']:
            # The boundary itself is unconfirmed, so the cycle can never PASS or FAIL.
            result['status'] = 'INDETERMINATE'
            result['uncertain_intervals'].append({'start_s': cycle['start_s'], 'end_s': cycle['end_s'],
                                                  'reason': '没有找到结束触发，本轮边界不确定'})
        results.append(result)
    counts = {status: sum(r['status'] == status for r in results) for status in ('PASS', 'FAIL', 'INDETERMINATE')}
    return {
        'sop_name': config['name'], 'source_video': source_video, 'mode': mode, 'triggers': triggers,
        'video_start_s': video_start, 'video_end_s': video_end,
        'cycle_count': len(results), 'counts': counts, 'cycles': results,
        'unassigned': unassigned_spans(cycles, video_start, video_end, events, config),
        'orphan_end_triggers': list(orphan_ends),
        'note': '自动切分依赖触发条件被识别到；未归入任何一轮的时段若出现步骤，可能漏切了一轮，请回看视频复核。',
    }


STATUS_TEXT = {'PASS': '符合', 'FAIL': '异常', 'INDETERMINATE': '需复核'}


def describe_trigger(trigger, labels):
    if trigger is None:
        return '下一轮开始'
    if trigger['type'] == 'requirements_complete':
        return '全部必做项完成（按位置和数量核对）'
    if trigger['type'].startswith('step_'):
        name = labels.get(str(trigger['label'])) or trigger['label']
        return f'步骤“{name}”{"开始" if trigger["type"] == "step_start" else "结束"}'
    hand = {'left': '左手', 'right': '右手', 'any': '任一只手', 'both': '双手'}[trigger['hand']]
    action = '进入' if trigger['type'] == 'region_enter' else '离开'
    dwell = f'（停留 ≥{trigger["min_dwell_s"]}s）' if trigger.get('min_dwell_s') else ''
    return f'{hand}{action}区域 {trigger["region"]}{dwell}'


def write_summary(summary, config, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for result in summary['cycles']:
        folder = f'cycle_{result["cycle_index"]:03d}'
        write_report(result, output / folder)
        problems = [issue['message'] for issue in result['issues']]
        if result['uncertain_intervals']:
            problems.append(f'{len(result["uncertain_intervals"])} 段无法确认')
        rows.append({'cycle': result['cycle_name'], 'start_s': result['cycle_start_s'], 'end_s': result['cycle_end_s'],
                     'duration_s': round(result['cycle_end_s'] - result['cycle_start_s'], 6),
                     'status': result['status'], 'complete': result['cycle_complete'],
                     'problems': '；'.join(problems), 'report': f'{folder}/report.md'})
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'cycles.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['cycle', 'start_s', 'end_s', 'duration_s', 'status',
                                                    'complete', 'problems', 'report'])
        writer.writeheader()
        writer.writerows(rows)
    counts = summary['counts']
    lines = [f'# {summary["sop_name"]}：多轮检查汇总', '', f'视频：{summary["source_video"]}']
    if summary['mode'] == 'auto':
        start, end = summary['triggers']
        lines.append(f'切分方式：自动。开始＝{describe_trigger(start, config["labels"])}；'
                     f'结束＝{describe_trigger(end, config["labels"])}')
    else:
        lines.append('切分方式：手动时间段')
    lines += ['', f'共 {summary["cycle_count"]} 轮：符合 {counts["PASS"]}，异常 {counts["FAIL"]}，需复核 {counts["INDETERMINATE"]}。', '',
              '| 轮次 | 开始（秒） | 结束（秒） | 耗时（秒） | 结果 | 问题 | 详细报告 |', '|---|---:|---:|---:|---|---|---|']
    for row in rows:
        problems = row['problems'].replace('|', '\\|') or '—'
        lines.append(f'| {row["cycle"]} | {row["start_s"]:.3f} | {row["end_s"]:.3f} | {row["duration_s"]:.3f} | '
                     f'{STATUS_TEXT[row["status"]]} | {problems} | [{row["report"]}]({row["report"]}) |')
    flagged = [span for span in summary['unassigned'] if span['steps_seen']]
    if flagged:
        lines += ['', '以下时段不属于任何一轮，但识别到了步骤，可能漏切了一轮或轮次不完整：']
        for span in flagged:
            names = '、'.join(str(config['labels'].get(str(label)) or label) for label in span['steps_seen'])
            lines.append(f'- {span["start_s"]:.3f}–{span["end_s"]:.3f} 秒：{names}')
    if summary['orphan_end_triggers']:
        lines += ['', '以下结束触发之前没有对应的开始触发（可能缺少开始，或结束步骤重复）：']
        lines += [f'- {time:.3f} 秒' for time in summary['orphan_end_triggers']]
    lines += ['', summary['note']]
    (output / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
