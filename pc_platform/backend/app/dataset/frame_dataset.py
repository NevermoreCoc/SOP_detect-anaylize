"""Per-frame labels and features from a reviewed truth timeline, for training a frame-wise step model (T1, MS-TCN).

One row per sampled frame of a finished platform run (the run's cached video
facts and its recipe/binding snapshots), labelled from the saved truth of that
recording:
  label       the step being done (truth check id); ``none`` inside a reviewed
              range but in no truth segment
              (truth v3: unmarked reviewed time is "no step completed here");
              empty outside every reviewed range (unknown, leave out of the loss)
  target      the segment's target, if the truth names one
  occluded    1 when the person marked the completion as not visible
  completion  1 on the frame where a segment completes (its end time)
  reviewed    1 inside a reviewed range
Features are what the rules see, per frame:
  obj:<object>:present|cx|cy|w|h|conf   most confident box, normalized to the frame
  hands:count, hand<i>:present|gx|gy|wx|wy|curl   up to two hands, ordered left to right
  state:<check>   the check's frame condition: 1, 0, or empty when unknown
Absent objects and hands are 0 with present 0, so a model can use the columns
as they are. The manifest records each recording's purpose: split train and
test by recording, and never score a model on a recording it was trained on.
Development data only: nothing here is evidence for a run's judgment. No
computer-vision dependencies.

    .\\.venv\\Scripts\\python.exe frame_dataset.py --run 20261118-153308-948b --output outputs/frame_dataset_20261118
"""
import argparse
import csv
import json
from pathlib import Path

import app.video.truth_timeline as truth_timeline
from app.project_config import ROOT

SCHEMA = 'sop.frame_dataset.v1'
MAX_HANDS = 2
EPS = 1e-6
NONE = 'none'
SPLIT_OF_PURPOSE = {'training': 'train', 'tuning': 'validation', 'test': 'test'}


def frame_labels(times, rows, reviewed):
    """Label, target, occluded, completion and reviewed flag for each frame time.

    A frame belongs to the segment with start <= t < end; the completion flag
    goes to the first frame at or after the segment's end (the last frame when
    the end is past the frames).
    """
    inside = lambda t: any(r['start_s'] - EPS <= t <= r['end_s'] + EPS for r in reviewed)  # noqa: E731
    out = [{'label': NONE if inside(t) else '', 'target': '', 'occluded': 0, 'completion': 0, 'reviewed': int(inside(t))}
           for t in times]
    for row in sorted(rows, key=lambda r: r['start_s']):
        for i, t in enumerate(times):
            if row['start_s'] - EPS <= t < row['end_s'] - EPS:
                out[i].update(label=row['check'], target=row.get('target') or '', occluded=int(bool(row.get('occluded'))))
        done = next((i for i, t in enumerate(times) if t >= row['end_s'] - EPS), len(times) - 1)
        if times:
            out[done]['completion'] = 1
    return out


def feature_columns(objects, checks):
    cols = [f'obj:{o}:{k}' for o in objects for k in ('present', 'cx', 'cy', 'w', 'h', 'conf')]
    cols.append('hands:count')
    cols += [f'hand{i}:{k}' for i in range(MAX_HANDS) for k in ('present', 'gx', 'gy', 'wx', 'wy', 'curl')]
    cols += [f'state:{c}' for c in checks]
    return cols


def frame_features(frame, objects, size, states):
    """Feature values of one frame (same order as feature_columns). states: {check: True/False/None}."""
    width, height = size
    values = []
    for obj in objects:
        found = frame.all_boxes(obj)
        if found:
            (x1, y1, x2, y2), conf = found[0]
            values += [1, (x1 + x2) / 2 / width, (y1 + y2) / 2 / height, (x2 - x1) / width, (y2 - y1) / height, conf]
        else:
            values += [0, 0, 0, 0, 0, 0]
    hands = sorted(frame.hands, key=lambda h: h['grip'][0])[:MAX_HANDS]
    values.append(len(frame.hands))
    for i in range(MAX_HANDS):
        if i < len(hands):
            h = hands[i]
            wrist = h.get('wrist') or (0, 0)
            values += [1, h['grip'][0] / width, h['grip'][1] / height, wrist[0] / width, wrist[1] / height,
                       h.get('curl') if h.get('curl') is not None else 0]
        else:
            values += [0, 0, 0, 0, 0, 0]
    values += ['' if states[c] is None else int(states[c]) for c in states]
    return values


def build(frames, size, objects, states, rows, reviewed):
    """(columns, table rows): label columns first, then features."""
    checks = list(states)
    labels = frame_labels([f.time_s for f in frames], rows, reviewed)
    columns = ['t', 'label', 'target', 'occluded', 'completion', 'reviewed'] + feature_columns(objects, checks)
    table = []
    for i, (frame, lab) in enumerate(zip(frames, labels)):
        per_check = {c: states[c][i] for c in checks}
        table.append([round(frame.time_s, 3), lab['label'], lab['target'], lab['occluded'], lab['completion'], lab['reviewed']]
                     + [round(v, 5) if isinstance(v, float) else v for v in frame_features(frame, objects, size, per_check)])
    return columns, table


def label_counts(table):
    counts = {}
    for row in table:
        if row[5]:
            counts[row[1]] = counts.get(row[1], 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def write_run(output, run_id, columns, table, meta):
    folder = Path(output) / run_id
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'frames.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(columns)
        writer.writerows(table)
    (folder / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def manifest(entries):
    """Recordings by split (from their purpose); one recording never lands in two splits."""
    splits = {}
    for e in entries:
        splits.setdefault(SPLIT_OF_PURPOSE.get(e['purpose'], 'unassigned'), []).append(e['run'])
    by_video = {}
    for e in entries:
        by_video.setdefault(e['videoSha256'], set()).add(SPLIT_OF_PURPOSE.get(e['purpose'], 'unassigned'))
    mixed = [sha for sha, s in by_video.items() if len(s) > 1]
    if mixed:
        raise ValueError(f'同一段录像不能同时出现在两个划分里：{", ".join(s[:16] for s in mixed)}')
    return {'schemaVersion': SCHEMA, 'runs': entries, 'splits': splits,
            'note': '按录像用途划分：训练→train、调参→validation、测试→test；未标用途的录像不进任何划分。'
                    '只是开发数据，不能当验收证据。'}


def run_dataset(store, run_id, truth_store, truth_version=None):
    """(columns, table, meta) for one finished run against the latest (or given) truth of its recording."""
    from app.recognition.recognition_engine import build_frames, load_facts, recognize   # loads facts; kept out of import time
    run = store.read_run(run_id)
    if run['status'] != 'done':
        raise ValueError(f'运行 {run_id} 还没有完成')
    video, recipe, binding, window = run['video'], run['recipe'], run['binding'], run['window']
    truth = truth_store.read(video['sha256'], recipe['id'], truth_version)
    if truth is None:
        raise ValueError(f'运行 {run_id} 的录像还没有保存过真值')
    size = (video['width'], video['height'])
    frames = build_frames(load_facts(ROOT / run['factsDir'], binding), binding, size, window['start_s'], window['end_s'])
    _, recognized = recognize(frames, recipe, binding, run.get('developmentTrust', ()))
    objects = sorted(binding['objects'])
    columns, table = build(frames, size, objects, recognized['states'], truth['rows'], truth.get('reviewed') or [window])
    known = {c['id'] for card in recipe['cards'] for c in card['checks']}
    meta = {'schemaVersion': SCHEMA, 'run': run_id, 'videoSha256': video['sha256'], 'purpose': video.get('purpose') or '',
            'recipe': {'id': recipe['id'], 'version': recipe.get('version')},
            'binding': {'id': binding['id'], 'version': binding.get('version')},
            'truth': {'version': truth['version'], 'recipeVersion': truth.get('recipeVersion'), 'by': truth.get('by')},
            'window': window, 'frames': len(table), 'labels': label_counts(table),
            'unknownLabels': sorted({r['check'] for r in truth['rows']} - known),
            'columns': columns}
    return columns, table, meta


def main():
    from app.storage import Store
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--run', action='append', required=True, help='已完成的平台运行编号，可给多次')
    parser.add_argument('--data', type=Path, default=ROOT / 'platform_data', help='平台数据目录')
    parser.add_argument('--truth', type=Path, default=truth_timeline.TRUTH_ROOT, help='真值目录')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    store, truths, entries = Store(args.data), truth_timeline.TruthStore(args.truth), []
    for run_id in args.run:
        columns, table, meta = run_dataset(store, run_id, truths)
        write_run(args.output, run_id, columns, table, meta)
        entries.append({k: meta[k] for k in ('run', 'videoSha256', 'purpose', 'frames')} | {'truthVersion': meta['truth']['version']})
        print(f"{run_id}: {meta['frames']} 帧，录像用途 {meta['purpose'] or '未标'}，标签 {meta['labels']}")
    (args.output / 'manifest.json').write_text(json.dumps(manifest(entries), ensure_ascii=False, indent=2) + '\n',
                                              encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
