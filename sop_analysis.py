"""Analyze one explicitly bounded SOP cycle from timestamped action intervals.

No computer-vision dependencies: human annotations and model predictions use the
same event format. Unobserved/low-confidence intervals never count as Idle.
"""
import argparse
import csv
import json
import math
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from project_config import SOP_PATH
from sop_requirements import check_requirements, validate_requirements

# "rule" comes from the region rule recognizer and is trusted like a manual label.
EVENT_STATUSES = {"manual", "rule", "predicted", "no_hand", "unknown", "warming_up"}


@dataclass(frozen=True)
class Event:
    source_video: str
    start_s: float
    end_s: float
    label: int | None
    confidence: float | None = None
    status: str = "manual"
    target_id: str | None = None
    completed_units: int | None = None
    completed: bool | None = None


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    validate_config(config)
    return config


def validate_config(config):
    if config.get("confirmed") is not True:
        raise ValueError("SOP 尚未确认。请先填写 SOP填写表.md；演示请使用 examples/demo_sop.json。")
    labels = config.get("labels", {})
    steps = config.get("steps", [])
    if not steps:
        raise ValueError("至少需要一个步骤。")
    order = [step["label"] for step in steps]
    if any(type(label) is not int for label in order) or len(set(order)) != len(order):
        raise ValueError("第一版每个步骤使用一个不同的整数标签；相同动作的多个步骤需分开定义。")
    idle = config.get("idle_label", 0)
    if type(idle) is not int or idle in order:
        raise ValueError("背景标签必须是与步骤不同的整数。")
    for label in order + [idle]:
        if not isinstance(labels.get(str(label)), str) or not labels[str(label)].strip():
            raise ValueError(f"标签 {label} 的动作名称尚未填写。")
    threshold = config.get("confidence_threshold", 0.7)
    if not isinstance(threshold, (float, int)) or not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("置信度阈值必须在 0 到 1 之间。")
    if type(config.get("allow_repeats", False)) is not bool:
        raise ValueError("allow_repeats 必须为 true 或 false。")
    for step in steps:
        bounds = [step.get("min_duration_s"), step.get("max_duration_s")]
        if any(v is not None and (not isinstance(v, (float, int)) or not math.isfinite(v) or v < 0) for v in bounds):
            raise ValueError("时长阈值必须为非负秒数，或留空 null。")
        if all(v is not None for v in bounds) and bounds[0] > bounds[1]:
            raise ValueError("最短时长不能大于最长时长。")
    validate_requirements(config)


def read_completion(value):
    value = (value or '').strip().lower()
    if not value:
        return None
    if value not in ('true', 'false', '1', '0'):
        raise ValueError('completed 必须为 true/false、1/0 或留空')
    return value in ('true', '1')


def read_events(path):
    events = []
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"source_video", "start_s", "end_s", "label", "status"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"事件表必须含有这些列: {sorted(required)}")
        for line, row in enumerate(reader, 2):
            try:
                events.append(Event(
                    row["source_video"].strip(), float(row["start_s"]), float(row["end_s"]),
                    int(row["label"]) if row["label"].strip() else None,
                    float(row["confidence"]) if row.get("confidence", "").strip() else None,
                    row["status"].strip(),
                    (row.get('target_id') or '').strip() or None,
                    int(row['completed_units']) if (row.get('completed_units') or '').strip() else None,
                    read_completion(row.get('completed')),
                ))
            except (ValueError, KeyError) as error:
                raise ValueError(f"事件表第 {line} 行无效: {error}") from error
    return events


def write_events(path, events):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(Event.__dataclass_fields__))
        writer.writeheader()
        writer.writerows(asdict(event) for event in events)


def analyze_cycle(events, config, source_video, start_s, end_s, evidence=None):
    validate_config(config)
    if not source_video or not math.isfinite(start_s) or not math.isfinite(end_s) or start_s < 0 or end_s <= start_s:
        raise ValueError("需要视频名称和有效的一轮起止时间（秒）。")
    selected = []
    for event in events:
        if event.source_video != source_video:
            continue
        if not math.isfinite(event.start_s) or not math.isfinite(event.end_s) or event.start_s < 0 or event.end_s <= event.start_s:
            raise ValueError("事件时间必须为有限非负数，且结束时间大于开始时间。")
        if event.status not in EVENT_STATUSES:
            raise ValueError(f"不支持的事件状态: {event.status}")
        if event.confidence is not None and (not math.isfinite(event.confidence) or not 0 <= event.confidence <= 1):
            raise ValueError("事件置信度必须为 0 到 1。")
        if event.target_id is not None and (not isinstance(event.target_id, str) or not event.target_id.strip()):
            raise ValueError('target_id 必须为非空字符串或留空')
        if event.completed is not None and type(event.completed) is not bool:
            raise ValueError('completed 必须为布尔值或留空')
        if event.completed_units is not None and (type(event.completed_units) is not int or event.completed_units < 0
                                                  or event.completed is not True):
            raise ValueError('completed_units 必须为非负整数，并且 completed=true')
        if event.start_s < end_s and event.end_s > start_s:
            clipped = event.start_s < start_s or event.end_s > end_s
            selected.append(replace(event, start_s=max(start_s, event.start_s), end_s=min(end_s, event.end_s),
                                    completed=None if clipped else event.completed,
                                    completed_units=None if clipped else event.completed_units))
    selected.sort(key=lambda event: event.start_s)
    steps = {step["label"]: step for step in config["steps"]}
    expected = list(steps)
    idle = config.get("idle_label", 0)
    known = set(expected + [idle])
    threshold = config.get("confidence_threshold", 0.7)
    uncertain = []
    recognized = []
    cursor = start_s
    for event in selected:
        if event.start_s < cursor - 1e-6:
            raise ValueError("同一视频的动作片段不能重叠。")
        if event.start_s > cursor + 1e-6:
            uncertain.append({"start_s": cursor, "end_s": event.start_s, "reason": "未覆盖的时间段"})
        cursor = event.end_s
        trusted = event.status in ("manual", "rule") or (
            event.status == "predicted" and event.confidence is not None and event.confidence >= threshold
        )
        if not trusted or event.label not in known:
            uncertain.append({"start_s": event.start_s, "end_s": event.end_s, "reason": event.status if not trusted else "未定义的动作标签"})
        elif event.label != idle:
            # Adjacent chunks of the same action are one occurrence; an Idle or
            # unknown interval creates a boundary and must not be bridged.
            if (recognized and recognized[-1].label == event.label
                    and recognized[-1].target_id == event.target_id
                    and recognized[-1].completed is None and event.completed is None
                    and abs(recognized[-1].end_s - event.start_s) <= 1e-6):
                previous = recognized.pop()
                recognized.append(replace(event, start_s=previous.start_s))
            else:
                recognized.append(event)
    if cursor < end_s - 1e-6:
        uncertain.append({"start_s": cursor, "end_s": end_s, "reason": "未覆盖的时间段"})
    observed = [event.label for event in recognized]
    counts = Counter(observed)
    issues = []
    missing = [label for label in expected if label not in counts]
    for label in missing:
        issues.append({"type": "missing_step", "label": label, "message": f"缺少步骤：{config['labels'][str(label)]}"})
    first_order = list(dict.fromkeys(observed))
    present_expected = [label for label in expected if label in counts]
    # Rank decreases catch A -> B -> A even when repeats are permitted.
    ranks = {label: idx for idx, label in enumerate(expected)}
    if config.get('order_mode', 'strict') == 'strict' and (
            first_order != present_expected or any(ranks[b] < ranks[a] for a, b in zip(observed, observed[1:]))):
        issues.append({"type": "wrong_order", "message": "步骤顺序与 SOP 不符", "observed_order": observed})
    requirement_results = []
    if config.get('order_mode') == 'dependencies' or any(
            step.get('required_targets') or step.get('required_units') or step.get('requires_completion')
            for step in steps.values()):
        findings, gaps, requirement_results = check_requirements(recognized, config, start_s, end_s)
        issues.extend(findings)
        uncertain.extend(gaps)
    if not config.get("allow_repeats", False):
        for label, count in counts.items():
            if count > 1:
                issues.append({"type": "repeated_step", "label": label, "count": count, "message": f"步骤重复：{config['labels'][str(label)]}"})
    timeline = []
    for event in recognized:
        duration = event.end_s - event.start_s
        item = {**asdict(event), "action": config["labels"][str(event.label)], "duration_s": round(duration, 6)}
        timeline.append(item)
        step = steps[event.label]
        for key, issue_type, comparison in [("min_duration_s", "too_short", lambda a, b: a < b),
                                           ("max_duration_s", "timeout", lambda a, b: a > b)]:
            bound = step.get(key)
            if bound is not None and comparison(duration, bound):
                issues.append({"type": issue_type, "label": event.label, "start_s": event.start_s,
                               "end_s": event.end_s, "duration_s": duration, "limit_s": bound,
                               "message": f"{item['action']}耗时不符合{key}"})
    # Missing actions might have occurred in an unobservable gap. Keep them as
    # findings for review, but never certify Pass/Fail from incomplete evidence.
    status = "INDETERMINATE" if uncertain else ("FAIL" if issues else "PASS")
    return {
        "sop_name": config["name"], "source_video": source_video,
        "cycle_start_s": start_s, "cycle_end_s": end_s,
        "status": status, "evidence": evidence or (
            "视频模型推理" if any(e.status != "manual" for e in selected) else "人工标注"),
        "expected_order": expected, "observed_order": observed, "missing_steps": missing,
        "timeline": timeline, "issues": issues, "uncertain_intervals": uncertain,
        "order_mode": config.get('order_mode', 'strict'), "requirements": requirement_results,
        "all_required_completed": all(r['completed'] for r in requirement_results) if requirement_results else not missing,
        "completion_time_s": max((r['completed_at_s'] for r in requirement_results), default=None)
            if requirement_results and all(r['completed'] for r in requirement_results) else None,
        "note": "本报告仅检查已定义的流程和动作证据，不证明扭矩达标或装配质量；模型预测结果需人工复核，不代表动作识别准确率评估。",
    }


def write_report(result, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    status_text = {"PASS": "符合已定义规则", "FAIL": "发现流程异常", "INDETERMINATE": "证据不足，需要复核"}[result["status"]]
    lines = [f"# {result['sop_name']}：{status_text}", "", f"视频：{result['source_video']}",
             f"分析范围：{result['cycle_start_s']:.3f}–{result['cycle_end_s']:.3f} 秒；依据：{result['evidence']}", "",
             "| 动作 | 开始（秒） | 结束（秒） | 耗时（秒） |", "|---|---:|---:|---:|"]
    for item in result["timeline"]:
        name = item['action'].replace('|', '\\|').replace('\n', ' ')
        lines.append(f"| {name} | {item['start_s']:.3f} | {item['end_s']:.3f} | {item['duration_s']:.3f} |")
    lines.extend(["", "流程检查："])
    lines.extend(f"- {item['message']}" for item in result["issues"])
    if not result["issues"]:
        lines.append("- 未发现已定义规则下的异常。")
    if result["uncertain_intervals"]:
        lines.extend(["", "以下时间段无法确认动作，因此不能确认整轮是否合规："])
        lines.extend(f"- {item['start_s']:.3f}–{item['end_s']:.3f} 秒：{item['reason']}" for item in result["uncertain_intervals"])
    if result.get('requirements'):
        lines.extend(['', '| 必做项 | 完成证据 | 位置覆盖 | 数量证据 |', '|---|---|---|---|'])
        for requirement in result['requirements']:
            targets = '、'.join(requirement['observed_targets']) or '—'
            required = '、'.join(requirement['required_targets']) or '—'
            units = f"{requirement['observed_units']} / {requirement['required_units']}" if requirement['required_units'] else '—'
            lines.append(f"| {requirement['action']} | {'已确认' if requirement['completed'] else '未确认'} | {targets} / {required} | {units} |")
    lines.extend(["", result["note"]])
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    fields = ["action", "label", "start_s", "end_s", "duration_s", "confidence", "status", "source_video",
              'target_id', 'completed_units', 'completed']
    with (output / "timeline.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(result["timeline"])


def main():
    parser = argparse.ArgumentParser(description="从动作时间表检查单轮 SOP（开始/结束时间必须明确提供）")
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=SOP_PATH)
    parser.add_argument("--video", required=True, help="与事件表 source_video 完全一致")
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--end", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = analyze_cycle(read_events(args.events), load_config(args.config), args.video, args.start, args.end)
        write_report(result, args.output)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f"{result['status']}；报告已保存：{args.output.resolve() / 'report.md'}")


if __name__ == "__main__":
    main()
