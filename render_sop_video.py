"""Render a review video: step-6 boxes, recognized step, hand skeleton, evidence lanes and SOP status.

For human review only. Boxes come from saved detection samples (held at most
one sample interval); the SOP status panel is judged by the shared kernel from
the chosen trusted evidence. Candidate lanes are shown but never complete steps.
"""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from project_config import ROOT
from prototype_sop import platform_api
from sop_analysis import read_events
from recognition_primitives import Frame, contact, identities, in_region

PANEL_W, LANE_H = 470, 26
FONT = next((f for f in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf') if Path(f).exists()), None)
ACTION_NAMES = {14: '蘸漆', 11: '接头标记', 12: '指示器标记'}
ACTION_COLORS = {14: (66, 133, 244), 11: (245, 145, 30), 12: (200, 90, 200)}
TARGET_NAMES = {'coupling_A': '接头A', 'coupling_B': '接头B', 'indicator': '指示器', None: '位置未知'}
STATUS_NAMES = {'complete': '已完成', 'review': '待复核', 'partial': '部分完成', 'missing': '缺失',
                'unknown': '无法观测', 'waiting': '未开始'}


def active(events, t):
    return [e for e in events if e.start_s <= t < e.end_s and e.label in ACTION_NAMES]


def lane_spans(events, start_s, end_s, width):
    """Pixel spans [(x0, x1, label)] for action events within the window."""
    spans = []
    for e in events:
        if e.label not in ACTION_NAMES or e.end_s <= start_s or e.start_s >= end_s:
            continue
        x0 = (max(e.start_s, start_s) - start_s) / (end_s - start_s) * width
        x1 = (min(e.end_s, end_s) - start_s) / (end_s - start_s) * width
        spans.append((int(round(x0)), max(int(round(x0)) + 1, int(round(x1))), e.label))
    return spans


def sample_at(samples, times, t, hold):
    index = int(np.searchsorted(times, t + 1e-6)) - 1
    if index < 0 or t - times[index] > hold:
        return None
    return samples[index]


def class_names():
    manifest = json.loads((ROOT / 'data/object_fullframe_v3/training_ready/manifest.json').read_text(encoding='utf-8'))
    return {c['name']: c['display_name'] for c in manifest['classes']}


def status_series(start_s, end_s, step):
    """Kernel status of the step-6 card from the manual reference, every `step` seconds."""
    recipe = json.loads((ROOT / 'prototype_sop/recipes/oil-tank.json').read_text(encoding='utf-8'))
    binding = json.loads((ROOT / 'prototype_sop/bindings/oil-tank-station40.json').read_text(encoding='utf-8'))
    stream = platform_api.reference(binding, 'manual_reference')
    series = []
    for t in np.arange(start_s, end_s + 1e-6, step):
        seen = [o for o in stream['observations'] if o['end_s'] <= t]
        run = {**stream['run'], 'start_s': start_s, 'end_s': max(t, start_s + 1e-3), 'closed': False}
        result = platform_api.evaluate_run(recipe, binding, run, seen)
        card = next(c for c in result['cards'] if c['id'] == 'mark')
        series.append((float(t), card))
    return series


STEP_TEXT = {14: '6 蘸漆', 11: '6 接头作紧固标识', 12: '6 指示器作紧固标识'}


def recognized_step(rule_events, t):
    """Banner text for the rule-recognized step at time t, or None."""
    now = sorted(active(rule_events, t), key=lambda e: e.start_s)
    if not now:
        return None
    e = now[0]
    if e.label == 14:
        done = [x.completed_units for x in rule_events if x.label == 14 and x.completed_units and x.end_s <= e.end_s]
        return f'{STEP_TEXT[14]}（第{max(done)}次）' if e.completed_units else f'{STEP_TEXT[14]}（过程不完整）'
    return f'{STEP_TEXT[e.label]} · {TARGET_NAMES.get(e.target_id, e.target_id)}'


STEP6_OBJECTS = ('pen', 'paintCan', 'coupling', 'indicator')


def classes_of(binding, obj):
    return binding['objects'][obj]['classes']


def relevant(prediction, binding):
    return any(prediction['class_name'] in classes_of(binding, obj) for obj in STEP6_OBJECTS)


def step6_facts(predictions, binding):
    """(pen in can mouth, (touching, target)) by the same primitives the recipe's recognition uses."""
    model = binding['objects']['pen']['model']
    frame = Frame(None, {model: predictions}, [], {}, binding['objects'])
    in_mouth = in_region({'subject': 'pen', 'region': {'of': 'paintCan', 'part': 'upperHalf'}}, frame, 0)
    on_coupling, hits, _ = contact({'from': ['pen'], 'to': ['coupling'], 'absentTarget': 'notTouching'}, frame, 0)
    on_indicator, _, _ = contact({'from': ['pen'], 'to': ['indicator'], 'absentTarget': 'notTouching'}, frame, 0)
    named = identities(frame, 'coupling', binding['identity']['coupling'])
    if on_coupling is None or (on_coupling and on_indicator):
        touch = (None, None)
    elif on_indicator:
        touch = (True, 'indicator')
    elif on_coupling:
        touch = (True, named.get(tuple(hits[0][1])) if len(hits) == 1 else None)
    else:
        touch = (False, None)
    return in_mouth, touch, named


def draw_frame(frame, t, sample, binding, names, lanes, series, start_s, end_s, font, small, big=None, pen=None):
    h, w = frame.shape[:2]
    canvas = Image.new('RGB', (w + PANEL_W, h), (250, 250, 252))
    canvas.paste(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), (0, 0))
    d = ImageDraw.Draw(canvas)
    facts = None
    if sample is not None:
        preds = sample['predictions']
        in_mouth, touch, named = step6_facts(preds, binding)
        facts = (in_mouth, touch)
        can = next((p['bbox_xyxy'] for p in sorted(preds, key=lambda p: -p['confidence'])
                    if p['class_name'] in classes_of(binding, 'paintCan')), None)
        if can:
            mouth = [can[0], can[1], can[2], (can[1] + can[3]) / 2]
            d.rectangle(mouth, outline=(255, 210, 0), width=3)
        for p in (p for p in preds if relevant(p, binding)):
            x0, y0, x1, y1 = p['bbox_xyxy']
            color = (180, 180, 180)
            if p['class_name'] in classes_of(binding, 'pen'):
                color = (40, 200, 90) if in_mouth else (255, 255, 255)
            elif p['class_name'] in classes_of(binding, 'coupling'):
                color = (245, 145, 30)
            elif p['class_name'] in classes_of(binding, 'indicator'):
                color = (200, 90, 200)
            d.rectangle([x0, y0, x1, y1], outline=color, width=2)
            label = names.get(p['class_name'], p['class_name'])
            if tuple(p['bbox_xyxy']) in named:
                label += ' ' + TARGET_NAMES[named[tuple(p['bbox_xyxy'])]]
            d.text((x0 + 2, max(0, y0 - 18)), f'{label} {p["confidence"]:.2f}', fill=color, font=small,
                   stroke_width=2, stroke_fill=(0, 0, 0))
    if pen is not None:
        # Keypoint model: tip red when hidden (in the can), green when visible; tail blue.
        tx, ty, _ = pen['tip']
        lx, ly, _ = pen['tail']
        d.line([lx, ly, tx, ty], fill=(255, 255, 255), width=2)
        color = (230, 40, 40) if pen['cls'] == 1 else (40, 200, 90)
        d.ellipse([tx - 7, ty - 7, tx + 7, ty + 7], outline=color, width=3)
        d.ellipse([lx - 5, ly - 5, lx + 5, ly + 5], outline=(60, 120, 255), width=3)
        d.text((tx + 9, ty - 10), '笔头·入罐' if pen['cls'] == 1 else '笔头', fill=color, font=small,
               stroke_width=2, stroke_fill=(0, 0, 0))
    step = recognized_step(lanes[1][1], t)
    banner = f'识别工步：{step}' if step else '识别工步：—'
    bw = d.textlength(banner, font=big or font) + 24
    d.rectangle([8, 8, 8 + bw, 56], fill=(40, 160, 90) if step else (90, 95, 105))
    d.text((20, 14), banner, fill=(255, 255, 255), font=big or font)
    d.text((14, 62), '规则候选，未计入完成', fill=(255, 255, 255), font=small, stroke_width=2, stroke_fill=(0, 0, 0))
    x, y = w + 18, 16
    d.text((x, y), f'{int(t // 60):02d}:{t % 60:05.2f}  油箱工步6 回看', fill=(30, 40, 60), font=font)
    y += 36
    d.text((x, y), f'检测框：{"%.1f 秒的检测样本" % sample["source_time_s"] if sample else "本时刻无检测"}', fill=(100, 110, 125), font=small)
    y += 30
    if facts:
        state = {True: '是', False: '否', None: '未检测到笔或罐'}[facts[0]]
        on, ident = facts[1]
        touch = '否' if on is False else ('无法判断' if on is None else TARGET_NAMES.get(ident, '位置未知'))
        d.text((x, y), f'笔框伸进罐口（旧判据）：{state}', fill=(40, 120, 70) if facts[0] else (60, 60, 60), font=small)
        d.text((x, y + 24), f'笔框接触目标：{touch}', fill=(60, 60, 60), font=small)
    y += 62
    for title, events, note in lanes:
        now = active(events, t)
        text = '、'.join(ACTION_NAMES[e.label] + ('' if e.label == 14 else '·' + TARGET_NAMES.get(e.target_id, e.target_id))
                        for e in now) or '—'
        d.text((x, y), f'{title}：{text}', fill=(30, 40, 60), font=small)
        d.text((x, y + 22), note, fill=(130, 135, 150), font=small)
        y += 52
    status = next((card for ts, card in reversed(series) if ts <= t + 1e-6), None)
    if status:
        y += 6
        d.text((x, y), f'SOP核对：{STATUS_NAMES[status["status"]]}', fill=(30, 40, 60), font=font)
        d.text((x, y + 30), '依据人工复核，动作结束后计入', fill=(130, 135, 150), font=small)
        y += 58
        for c in status['checks']:
            if c['requirement']['type'] == 'count':
                line = f'蘸漆 {c["units"]}/{c["requirement"]["count"]} 次 · {STATUS_NAMES[c["status"]]}'
            else:
                covered = '、'.join(TARGET_NAMES.get(v, v) for v in c['covered']) or '无'
                name = {'mark-indicator': '指示器标记（人工确认）'}.get(c['id'], '接头标记')
                line = f'{name} {len(c["covered"])}/{len(c["targets"])}（{covered}）· {STATUS_NAMES[c["status"]]}'
            d.text((x, y), line, fill=(60, 60, 60), font=small)
            y += 24
            if c['status'] != 'complete' and c['reasons']:
                reason = c['reasons'][-1].split('：', 1)[-1]
                for k in range(0, len(reason), 24):
                    d.text((x + 12, y), reason[k:k + 24], fill=(150, 100, 30), font=small)
                    y += 22
    lane_w = PANEL_W - 36
    y = h - 30 - LANE_H * len(lanes) - 40
    d.text((x, y), f'时间轴 {start_s:.0f}–{end_s:.0f}秒  蓝蘸漆 橙接头 紫指示器', fill=(100, 110, 125), font=small)
    y += 28
    for title, events, _ in lanes:
        d.text((x, y + 3), title[:4], fill=(60, 60, 60), font=small)
        d.rectangle([x + 70, y, x + 70 + lane_w - 70, y + LANE_H - 6], fill=(232, 235, 241))
        for x0, x1, label in lane_spans(events, start_s, end_s, lane_w - 70):
            d.rectangle([x + 70 + x0, y, x + 70 + x1, y + LANE_H - 6], fill=ACTION_COLORS[label])
        y += LANE_H
    cursor = x + 70 + (t - start_s) / (end_s - start_s) * (lane_w - 70)
    d.line([cursor, y - LANE_H * len(lanes) - 2, cursor, y], fill=(220, 40, 40), width=2)
    d.text((x, h - 26), '规则与LSTM为候选证据，不计入完成', fill=(150, 100, 30), font=small)
    return cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)


def render(args):
    binding = json.loads(args.binding.read_text(encoding='utf-8'))
    samples = sorted((json.loads(l) for l in args.detections.read_text(encoding='utf-8').splitlines() if l.strip()),
                     key=lambda s: s['source_time_s'])
    times = np.array([s['source_time_s'] for s in samples])
    hold = float(np.median(np.diff(times))) * 1.5 if len(times) > 1 else 0.2
    keypoints = {}
    if args.pen_keypoints:
        for record in map(json.loads, args.pen_keypoints.read_text(encoding='utf-8').splitlines()):
            keypoints[round(record['source_time_s'], 2)] = record['pen']
    kp_times = np.array(sorted(keypoints))
    kp_list = [keypoints[k] for k in kp_times]
    lanes = [('人工依据', read_events(args.truth), '人工逐帧复核（修订版：戳罐不算蘸漆）'),
             ('规则候选', read_events(args.rules_events), args.rules_note),
             ('LSTM候选', read_events(args.lstm_events), '工步6试训模型，候选等级')]
    series = status_series(args.start, args.end, 0.5)
    font = ImageFont.truetype(FONT, 22) if FONT else ImageFont.load_default()
    big = ImageFont.truetype(FONT, 28) if FONT else font
    hands = None
    if args.hands:
        from utils import HandProcessor
        hands = HandProcessor()
    small = ImageFont.truetype(FONT, 17) if FONT else ImageFont.load_default()
    cap = cv2.VideoCapture(str(args.video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {args.video}')
    fps = cap.get(cv2.CAP_PROP_FPS)
    size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) + PANEL_W, int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    args.output.mkdir(parents=True, exist_ok=True)
    writers = [cv2.VideoWriter(str(args.output / 'sop_review.webm'), cv2.VideoWriter_fourcc(*'VP80'), fps, size),
               cv2.VideoWriter(str(args.output / 'sop_review.mp4'), cv2.VideoWriter_fourcc(*'mp4v'), fps, size)]
    written, previous = 0, -1.0
    while True:
        if not cap.grab():
            break
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
        if t < previous - 1e-6:
            raise ValueError('视频时间戳倒退')
        previous = t
        if t < args.start:
            continue
        if t >= args.end:
            break
        ok, frame = cap.retrieve()
        if not ok:
            raise ValueError('读帧失败')
        if hands is not None:
            # MediaPipe hand skeleton, tracked over consecutive frames (display only).
            hands.draw_landmarks(frame, hands.process_frame(frame))
        pen = sample_at(kp_list, kp_times, t, hold) if len(kp_times) else None
        image = draw_frame(frame, t, sample_at(samples, times, t, hold), binding, class_names(), lanes, series,
                           args.start, args.end, font, small, big, pen)
        for writer in writers:
            writer.write(image)
        written += 1
    cap.release()
    if hands is not None:
        hands.close()
    for writer in writers:
        writer.release()
    return written


def main():
    parser = argparse.ArgumentParser(description='生成工步6检测与SOP核对回看视频（人工复核用）')
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--detections', type=Path,
                        default=ROOT / 'outputs/paint_action_review_20261014_01/detections/detections.jsonl')
    parser.add_argument('--truth', type=Path, default=ROOT / 'data/step6_reference_v2/reviewed_events.csv')
    parser.add_argument('--rules-events', type=Path, default=ROOT / 'outputs/step6_atoms_dev_20261016/events.csv')
    parser.add_argument('--lstm-events', type=Path,
                        default=ROOT / 'outputs/paint_temporal_trial_20261014_01/candidate_events.csv')
    parser.add_argument('--binding', type=Path, default=ROOT / 'prototype_sop/bindings/oil-tank-station40.json',
                        help='工位绑定：对象到检测类别、接头A/B身份规则')
    parser.add_argument('--rules-note', default='识别配置：罐口进出过程、接头身份', help='规则候选泳道说明')
    parser.add_argument('--pen-keypoints', type=Path, help='笔头关键点预测，给出时画笔头／笔尾')
    parser.add_argument('--start', type=float, default=310)
    parser.add_argument('--end', type=float, default=355)
    parser.add_argument('--hands', action=argparse.BooleanOptionalAction, default=True,
                        help='叠加MediaPipe手部骨骼（仅显示，不参与判定）')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        count = render(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f'已写入 {count} 帧：{(args.output / "sop_review.webm").resolve()}')


if __name__ == '__main__':
    main()
