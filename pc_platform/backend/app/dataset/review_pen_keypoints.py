"""Compare pen keypoint predictions with annotated labels for one dataset split.

Reports per image: tip-hidden class match and tip / tail pixel error. For a
split cut from the training recording this is a development diagnostic only.
"""
import argparse
import json
import math
from pathlib import Path


def read_label(path, width, height):
    """YOLO-pose label line -> {'cls', 'tip': (x, y) | None, 'tail': (x, y) | None} or None (no pen)."""
    text = Path(path).read_text(encoding='utf-8').strip()
    if not text:
        return None
    v = text.split()
    point = lambda i: (float(v[i]) * width, float(v[i + 1]) * height) if int(float(v[i + 2])) else None
    return {'cls': int(v[0]), 'tip': point(5), 'tail': point(8)}


def compare(label, prediction):
    if label is None:
        return {'labeled': False, 'predicted': prediction is not None}
    if prediction is None:
        return {'labeled': True, 'predicted': False}
    row = {'labeled': True, 'predicted': True, 'class_match': prediction['cls'] == label['cls'],
           'label_cls': label['cls'], 'pred_cls': prediction['cls']}
    for name in ('tip', 'tail'):
        row[f'{name}_error_px'] = (math.dist(label[name], prediction[name][:2]) if label[name] else None)
    return row


def summarize(rows):
    pairs = [r for r in rows if r['labeled'] and r['predicted']]
    errors = lambda k: sorted(r[k] for r in pairs if r.get(k) is not None)
    median = lambda v: v[len(v) // 2] if v else None
    tip, tail = errors('tip_error_px'), errors('tail_error_px')
    hidden = [r for r in pairs if r['label_cls'] == 1]
    return {'images': len(rows), 'labeled': sum(r['labeled'] for r in rows), 'missed': sum(
        r['labeled'] and not r['predicted'] for r in rows), 'class_match': sum(r['class_match'] for r in pairs),
        'hidden_labeled': len(hidden), 'hidden_found': sum(r['pred_cls'] == 1 for r in hidden),
        'visible_called_hidden': sum(r['label_cls'] == 0 and r['pred_cls'] == 1 for r in pairs),
        'tip_error_median_px': median(tip), 'tip_error_max_px': tip[-1] if tip else None,
        'tail_error_median_px': median(tail), 'tail_error_max_px': tail[-1] if tail else None}


def main():
    parser = argparse.ArgumentParser(description='对照笔头／笔尾标注检查关键点预测（开发诊断）')
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--split', default='val')
    parser.add_argument('--predictions', type=Path, required=True, help='train_pen_keypoints.py predict 输出')
    parser.add_argument('--size', type=int, nargs=2, default=[544, 960])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    preds = {round(r['source_time_s'], 2): r['pen'] for r in map(json.loads, args.predictions.read_text(
        encoding='utf-8').splitlines()) if r}
    rows = []
    for label in sorted((args.dataset / 'labels' / args.split).glob('*.txt')):
        t = round(float(label.stem.split('_')[1]), 2)
        if t not in preds:
            raise ValueError(f'预测中没有 {label.stem}')
        rows.append({'image': label.stem, **compare(read_label(label, *args.size), preds[t])})
    result = {'split': args.split, 'role': 'development_only', 'summary': summarize(rows), 'images': rows}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps(result['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
