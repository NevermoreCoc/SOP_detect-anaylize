"""How stable a binding's A/B identity rule is over a recording: an analysis report, changes nothing.

The rule (e.g. "the coupling nearer the level indicator is A") is applied in
every frame. Boxes of the same object are linked frame to frame by overlap into
tracks, i.e. presumed physical parts. A track whose label switches between A
and B means the rule named the same part differently, for example after the
tank turned. Also reports how often the rule can decide at all.

Needs only the facts cache, no video:

    .\\.venv\\Scripts\\python.exe identity_stability.py --facts platform_data/facts/<id> --start 150 --end 346 \\
        --output outputs/identity_stability_20261109
"""
import argparse
import json
from pathlib import Path

import app.configs as sop_configs
from app.recognition.recognition_engine import build_frames, load_facts
from app.recognition.recognition_primitives import identities

IOU_LINK = 0.3


def iou(a, b):
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def link_tracks(frames, obj, min_iou=IOU_LINK, max_gap=5):
    """Per frame: [(track id, box)], each box joined to the best-overlapping track seen within max_gap frames."""
    tracks, out, next_id = {}, [], 0      # track id -> (last frame index, last box)
    for i, frame in enumerate(frames):
        boxes = [b for b, _ in frame.all_boxes(obj)]
        pairs = sorted(((iou(box, last), tid, j) for j, box in enumerate(boxes) for tid, (seen, last) in tracks.items()
                        if i - seen <= max_gap), reverse=True)
        taken, assigned = set(), {}
        for score, tid, j in pairs:
            if score < min_iou or tid in taken or j in assigned:
                continue
            taken.add(tid)
            assigned[j] = tid
        row = []
        for j, box in enumerate(boxes):
            if j not in assigned:
                assigned[j], next_id = next_id, next_id + 1
            tracks[assigned[j]] = (i, box)
            row.append((assigned[j], box))
        out.append(row)
    return out


def stability(frames, obj, rule):
    """Decidability and label flips of an identity rule along linked tracks."""
    linked = link_tracks(frames, obj)
    with_object = decided = 0
    labels = {}                            # track id -> [(time, label)]
    for frame, row in zip(frames, linked):
        if not row:
            continue
        with_object += 1
        named = identities(frame, obj, rule)
        if named:
            decided += 1
        for tid, box in row:
            label = named.get(tuple(box))
            if label is not None:
                labels.setdefault(tid, []).append((frame.time_s, label))
    tracks, flips = [], []
    for tid, seq in sorted(labels.items()):
        changes = [(a, b) for a, b in zip(seq, seq[1:]) if a[1] != b[1]]
        counts = {}
        for _, label in seq:
            counts[label] = counts.get(label, 0) + 1
        tracks.append({'track': tid, 'from_s': seq[0][0], 'to_s': seq[-1][0], 'labelled': len(seq), 'labels': counts,
                       'flips': len(changes)})
        flips += [{'track': tid, 'at_s': b[0], 'from': a[1], 'to': b[1]} for a, b in changes]
    return {'framesWithObject': with_object, 'framesDecided': decided,
            'decidedShare': round(decided / with_object, 4) if with_object else None,
            'tracks': tracks, 'flips': flips, 'totalFlips': len(flips)}


def write_report(result, output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'identity_stability.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                                    encoding='utf-8', newline='\n')
    lines = ['# 身份规则稳定性（分析报告，不改变任何判定）', '',
             f"录像时间段 {result['start_s']}–{result['end_s']} 秒；facts：`{result['facts']}`；工位绑定 {result['binding']}", '']
    for obj, r in result['objects'].items():
        rule = result['rules'][obj]
        lines += [f"## {obj}（规则：{rule.get('rule')}，参照 {rule.get('reference', '—')}）", '',
                  f"- 看到该对象的帧：{r['framesWithObject']}；规则能定出身份的帧：{r['framesDecided']}"
                  f"（{(r['decidedShare'] or 0) * 100:.1f}%）",
                  f"- 按框重叠串成的轨迹（推定为同一个零件）：{len(r['tracks'])} 条，被定过身份的轨迹里身份翻转共 {r['totalFlips']} 次", '']
        if r['tracks']:
            lines += ['| 轨迹 | 时间（秒） | 定出身份的帧 | 各身份帧数 | 翻转 |', '|---|---|---|---|---|']
            lines += [f"| {t['track']} | {t['from_s']}–{t['to_s']} | {t['labelled']} | "
                      f"{'，'.join(f'{k} {v}' for k, v in t['labels'].items())} | {t['flips']} |" for t in r['tracks']]
            lines.append('')
        if r['flips']:
            lines += ['翻转时刻：' + '；'.join(f"轨迹{f['track']} {f['at_s']} 秒 {f['from']}→{f['to']}" for f in r['flips'][:30]), '']
    lines += ['说明：轨迹只按相邻帧检测框的重叠连接，零件被挡、相邻两个接头框重叠时可能连错，翻转次数是上限估计。',
              '“翻转”说明规则在不同时刻把同一个零件叫成了不同的名字，例如油箱转动后远近关系改变；它不说明哪一次叫对了。']
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--facts', type=Path, required=True, help='画面信息缓存目录')
    parser.add_argument('--binding', default='oil-tank-station40-reference')
    parser.add_argument('--binding-version', type=int)
    parser.add_argument('--width', type=int, default=544)
    parser.add_argument('--height', type=int, default=960)
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    binding = sop_configs.load('bindings', args.binding, args.binding_version)
    frames = build_frames(load_facts(args.facts, binding), binding, (args.width, args.height), args.start, args.end)
    rules = {obj: rule for obj, rule in binding.get('identity', {}).items() if rule.get('rule') == 'nearer_to'}
    result = {'facts': str(args.facts), 'binding': f"{binding['id']} v{binding['version']}",
              'start_s': args.start, 'end_s': args.end, 'rules': rules,
              'objects': {obj: stability(frames, obj, rule) for obj, rule in rules.items()}}
    write_report(result, args.output)
    for obj, r in result['objects'].items():
        print(f"{obj}：可定身份 {r['framesDecided']}/{r['framesWithObject']} 帧，轨迹 {len(r['tracks'])} 条，翻转 {r['totalFlips']} 次")


if __name__ == '__main__':
    main()
