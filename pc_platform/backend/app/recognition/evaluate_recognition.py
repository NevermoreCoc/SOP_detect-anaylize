"""Score recognized action events against reviewed ground truth, per event and per cycle.

Ground truth and predictions use the same event CSV format as sop_analysis.
The evaluated video is compared by content fingerprint with every recording in
the training lineage: a video that trained or tuned anything can only be
reported as a development check, never as independent acceptance.
No computer-vision dependencies.
"""
import argparse
import csv
import glob
import hashlib
import json
import re
from pathlib import Path

import app.video.video_registry as video_registry
from app.project_config import ROOT
from app.analysis.sop_analysis import analyze_cycle, load_config, read_events

DEFAULT_LINEAGE = ['data/**/annotations.json', 'data/**/manifest.json', 'data/annotation_*.csv',
                   'outputs/*/summary.json', 'outputs/*/reference/action_reference.json']
SHA = re.compile(r'[0-9a-f]{64}')
_hashes = {}


def file_sha256(path):
    path = Path(path).resolve()
    if path not in _hashes:
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        _hashes[path] = digest.hexdigest()
    return _hashes[path]


def lineage_fingerprints(paths):
    """Video fingerprints used by training/tuning: recorded hashes plus hashes of recorded paths."""
    found, unresolved = {}, set()

    def add_path(value, origin):
        candidate = Path(value)
        if candidate.suffix.lower() in ('.mp4', '.avi', '.mov', '.mkv'):
            if candidate.is_file():
                found.setdefault(file_sha256(candidate), origin)
            else:
                unresolved.add(str(value))

    def walk(value, key, origin):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k, origin)
        elif isinstance(value, list):
            for v in value:
                walk(v, key, origin)
        elif isinstance(value, str):
            lowered = key.lower()
            if 'video' in lowered and 'sha' in lowered and SHA.fullmatch(value):
                found.setdefault(value, origin)
            elif 'video' in lowered:
                add_path(value, origin)

    for path in paths:
        path = Path(path)
        if path.suffix == '.csv':
            with path.open(encoding='utf-8-sig', newline='') as handle:
                for row in csv.DictReader(handle):
                    if row.get('source_video'):
                        add_path(row['source_video'], str(path))
        else:
            walk(json.loads(path.read_text(encoding='utf-8-sig')), '', str(path))
    return found, sorted(unresolved)


def event_key(event, adapter):
    if adapter is None:
        return str(event.label)
    mapped = adapter['labels'].get(str(event.label))
    return f"{mapped['action']}/{mapped['subject']}" if mapped else None


def is_action(event, idle_labels):
    return event.label is not None and event.label not in idle_labels


def trusted_prediction(event, threshold, include_candidates=False):
    return event.status in ('manual', 'rule') or (include_candidates and event.status == 'candidate') or (
        event.status == 'predicted' and event.confidence is not None and event.confidence >= threshold)


def overlap(a, b):
    return max(0.0, min(a.end_s, b.end_s) - max(a.start_s, b.start_s))


def iou(a, b):
    inter = overlap(a, b)
    return inter / (max(a.end_s, b.end_s) - min(a.start_s, b.start_s)) if inter > 0 else 0.0


def clip(events, start_s, end_s):
    return [e for e in events if e.end_s > start_s and e.start_s < end_s]


def score_events(truth, predictions, adapter=None, idle_labels=(0,), threshold=0.7, min_iou=0.3,
                 include_candidates=False):
    """One-to-one temporal matching per action key, greedy by IoU."""
    truth = [e for e in truth if is_action(e, idle_labels) and event_key(e, adapter)]
    trusted = [e for e in predictions if trusted_prediction(e, threshold, include_candidates)]
    preds = [e for e in trusted if is_action(e, idle_labels) and event_key(e, adapter)]
    keys = sorted({event_key(e, adapter) for e in truth + preds})
    per_key, matched_all = [], []
    for key in keys:
        t = [e for e in truth if event_key(e, adapter) == key]
        p = [e for e in preds if event_key(e, adapter) == key]
        pairs = sorted(((iou(a, b), i, j) for i, a in enumerate(t) for j, b in enumerate(p)), reverse=True)
        used_t, used_p, matches = set(), set(), []
        for score, i, j in pairs:
            if score < min_iou or i in used_t or j in used_p:
                continue
            used_t.add(i)
            used_p.add(j)
            matches.append((t[i], p[j], score))
        matched_all += matches
        starts = [abs(a.start_s - b.start_s) for a, b, _ in matches]
        ends = [abs(a.end_s - b.end_s) for a, b, _ in matches]
        with_target = [(a, b) for a, b, _ in matches if a.target_id is not None]
        per_key.append({
            'key': key, 'truth': len(t), 'predicted': len(p), 'matched': len(matches),
            'missed': len(t) - len(matches), 'false_alarms': len(p) - len(matches),
            'precision': len(matches) / len(p) if p else None, 'recall': len(matches) / len(t) if t else None,
            'start_error_mean_s': sum(starts) / len(starts) if starts else None,
            'start_error_max_s': max(starts, default=None),
            'end_error_mean_s': sum(ends) / len(ends) if ends else None, 'end_error_max_s': max(ends, default=None),
            'target_checked': len(with_target),
            'target_correct': sum(b.target_id == a.target_id for a, b in with_target),
            'target_missing': sum(b.target_id is None for a, b in with_target),
            'target_wrong': sum(b.target_id not in (None, a.target_id) for a, b in with_target),
        })
    action_time = sum(e.end_s - e.start_s for e in truth)
    seen = 0.0
    for e in truth:
        spans = sorted((max(e.start_s, p.start_s), min(e.end_s, p.end_s)) for p in trusted if overlap(e, p) > 0)
        cursor = e.start_s
        for a, b in spans:
            if b > cursor:
                seen += b - max(a, cursor)
                cursor = b
    return {'per_key': per_key, 'min_iou': min_iou, 'threshold': threshold, 'include_candidates': include_candidates,
            'unknown_rate': 1 - seen / action_time if action_time else None,
            'truth_events': len(truth), 'predicted_events': len(preds),
            'matched_events': len(matched_all)}


def score_cycles(truth, predictions, config, source, cycles):
    rows = []
    for c in cycles:
        expected = analyze_cycle(truth, config, source, c['start_s'], c['end_s'])['status']
        got = analyze_cycle(predictions, config, source, c['start_s'], c['end_s'])['status']
        rows.append({'cycle': c['cycle'], 'start_s': c['start_s'], 'end_s': c['end_s'], 'truth': expected,
                     'predicted': got})
    return {'cycles': rows,
            'false_release': sum(r['predicted'] == 'PASS' and r['truth'] == 'FAIL' for r in rows),
            'false_alarm': sum(r['predicted'] == 'FAIL' and r['truth'] == 'PASS' for r in rows),
            'needs_review': sum(r['predicted'] == 'INDETERMINATE' for r in rows),
            'agreement': sum(r['predicted'] == r['truth'] for r in rows)}


def read_cycles(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as handle:
        return [{'cycle': row['cycle'], 'start_s': float(row['start_s']), 'end_s': float(row['end_s'])}
                for row in csv.DictReader(handle)]


def fmt(value, digits=3):
    return '—' if value is None else (f'{value:.{digits}f}' if isinstance(value, float) else str(value))


def write_report(result, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                        newline='\n')
    role = {'acceptance': '独立验收', 'development': '开发诊断（不是独立准确率）'}[result['role']]
    events = result['events']
    lines = [f'# 识别评测：{role}', '', f"视频指纹：`{result['video_sha256'][:16]}…`；范围 {result['start_s']}–{result['end_s']} 秒",
             f"泄漏检查：{result['leak_check']['message']}", '',
             f"匹配规则：同一动作、时间交并比 ≥ {events['min_iou']}；模型预测置信度 ≥ {events['threshold']} 才计入"
             + ("；候选等级事件也计入（评测候选能力本身）。" if events.get('include_candidates') else "。"),
             f"真值动作 {events['truth_events']} 个，计入预测 {events['predicted_events']} 个，一一匹配 {events['matched_events']} 个；"
             f"真值动作时间中模型无可信输出的比例（未知率）{fmt(events['unknown_rate'])}。", '',
             '| 动作 | 真值 | 预测 | 匹配 | 漏检 | 误报 | 起点误差均值/最大(秒) | 终点误差均值/最大(秒) | 位置 正确/缺失/错误 |',
             '|---|---:|---:|---:|---:|---:|---|---|---|']
    for k in events['per_key']:
        lines.append(f"| {k['key']} | {k['truth']} | {k['predicted']} | {k['matched']} | {k['missed']} | {k['false_alarms']} | "
                     f"{fmt(k['start_error_mean_s'])}/{fmt(k['start_error_max_s'])} | {fmt(k['end_error_mean_s'])}/{fmt(k['end_error_max_s'])} | "
                     f"{k['target_correct']}/{k['target_missing']}/{k['target_wrong']} |")
    if result.get('cycles'):
        c = result['cycles']
        lines += ['', f"整轮：{len(c['cycles'])} 轮，结论一致 {c['agreement']}，误放行 {c['false_release']}，误告警 {c['false_alarm']}，"
                      f"预测需复核 {c['needs_review']}。", '', '| 轮次 | 起止(秒) | 真值 | 预测 |', '|---|---|---|---|']
        lines += [f"| {r['cycle']} | {r['start_s']}–{r['end_s']} | {r['truth']} | {r['predicted']} |" for r in c['cycles']]
    lines += ['', '误放行指真值异常而预测通过；未知率与需复核单独统计，不算正确也不算漏做。']
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')


def run(args):
    truth = read_events(args.truth)
    predictions = read_events(args.predictions)
    sources = {e.source_video for e in truth}
    if len(sources) != 1:
        raise ValueError('真值事件表必须只含一个视频')
    source = next(iter(sources))
    predictions = [e for e in predictions if Path(e.source_video).resolve() == Path(source).resolve()]
    if not predictions:
        raise ValueError('预测事件表中没有与真值同一视频的记录')
    video_sha = file_sha256(args.video)
    lineage = [Path(p) for pattern in (args.lineage or DEFAULT_LINEAGE)
               for p in sorted(glob.glob(str(pattern if Path(pattern).is_absolute() else ROOT / pattern), recursive=True))]
    found, unresolved = lineage_fingerprints(lineage)
    leaked = found.get(video_sha)
    if leaked and args.role == 'acceptance':
        raise ValueError(f'该视频已出现在训练／调试谱系中（{leaked}），只能作为开发诊断，不能作为独立验收')
    entry = video_registry.find(video_sha, args.registry)
    purpose = video_registry.purpose_label(entry)
    if args.role == 'acceptance' and not video_registry.is_acceptance_recording(entry, found):
        raise ValueError(f'独立验收只能用登记为“测试”的录像，这段录像的用途是：{purpose}')
    leak = {'leaked': bool(leaked), 'origin': leaked, 'lineage_files': len(lineage), 'unresolved_paths': unresolved,
            'message': (f'该视频用于训练或调试（{leaked}）' if leaked else f'未在 {len(lineage)} 个训练谱系文件中发现该视频')
                       + (f'；{len(unresolved)} 个记录路径无法找到，未核对' if unresolved else '')
                       + f'；登记用途：{purpose}', 'purpose': (entry or {}).get('purpose')}
    config = load_config(args.config)
    adapter = json.loads(Path(args.adapter).read_text(encoding='utf-8')) if args.adapter else None
    idle = tuple(adapter['idleLabels']) if adapter else (config.get('idle_label', 0),)
    start = args.start if args.start is not None else min(e.start_s for e in truth)
    end = args.end if args.end is not None else max(e.end_s for e in truth)
    result = {'role': args.role, 'video_sha256': video_sha, 'start_s': start, 'end_s': end, 'leak_check': leak,
              'truth_file': str(args.truth), 'prediction_file': str(args.predictions),
              'events': score_events(clip(truth, start, end), clip(predictions, start, end), adapter, idle,
                                     config.get('confidence_threshold', 0.7), args.min_iou,
                                     getattr(args, 'include_candidates', False))}
    if args.cycles:
        result['cycles'] = score_cycles(truth, predictions, config, source, read_cycles(args.cycles))
    write_report(result, args.output)
    return result


def main():
    parser = argparse.ArgumentParser(description='识别结果对照人工真值的事件级与整轮级评测')
    parser.add_argument('--truth', type=Path, required=True, help='人工复核的事件表（真值）')
    parser.add_argument('--predictions', type=Path, required=True, help='模型或规则输出的事件表')
    parser.add_argument('--video', type=Path, required=True, help='被评测的原视频，用于内容指纹和泄漏检查')
    parser.add_argument('--config', type=Path, default=ROOT / 'config/sop.json')
    parser.add_argument('--adapter', type=Path, help='标签适配配置；给出时按动作原子＋对象比较')
    parser.add_argument('--cycles', type=Path, help='轮次表 CSV（cycle,start_s,end_s），给出时做整轮对照')
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--min-iou', type=float, default=0.3)
    parser.add_argument('--role', choices=['development', 'acceptance'], default='development')
    parser.add_argument('--registry', type=Path, default=video_registry.REGISTRY, help='录像登记表（验收须是用途为测试的录像）')
    parser.add_argument('--include-candidates', action='store_true', help='把 candidate 状态的事件计入预测，用于评测候选能力')
    parser.add_argument('--lineage', action='append', help='训练谱系文件的 glob（相对项目目录），可重复')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    try:
        result = run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f"{result['leak_check']['message']}；报告：{(args.output / 'report.md').resolve()}")


if __name__ == '__main__':
    main()
