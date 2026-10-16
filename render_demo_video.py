"""Clean demo video: recognized step banner, step progress chips, step-relevant boxes only.

Driven by a demo spec (JSON): event sources with an evidence level, banner
names, progress chips and the objects to show per step. Steps without
automatic recognition are shown as "待复核", never filled from manual labels.
"""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from project_config import ROOT
from sop_analysis import read_events
from step6_atoms import coupling_identities

FONT = next((f for f in ('C:/Windows/Fonts/msyhbd.ttc', 'C:/Windows/Fonts/msyh.ttc') if Path(f).exists()), None)
LEVEL_TEXT = {'auto': '自动识别', 'candidate': '候选 · 待确认', 'manual': '需人工确认'}
LEVEL_COLOR = {'auto': (34, 160, 90), 'candidate': (214, 140, 20), 'manual': (214, 140, 20)}
CHIP_COLORS = {'idle': ((60, 64, 72), (170, 175, 185)), 'active': ((40, 110, 220), (255, 255, 255)),
               'done': ((34, 150, 85), (255, 255, 255)), 'candidate': ((214, 140, 20), (255, 255, 255)),
               'manual': ((60, 64, 72), (240, 180, 70)), 'review': ((60, 64, 72), (240, 180, 70))}
HAND_CONNECTIONS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
                    (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]


def load_spec(path):
    spec = json.loads(Path(path).read_text(encoding='utf-8'))
    for source in spec['sources']:
        if source['level'] not in LEVEL_TEXT:
            raise ValueError(f"未知证据等级 {source['level']}")
    return spec


def load_events(spec):
    """Events from all sources, each tagged with its evidence level."""
    events = []
    for source in spec['sources']:
        for e in read_events(ROOT / source['path']):
            if e.label in source['labels'] and spec['start_s'] <= e.start_s < spec['end_s']:
                events.append((e, source['level']))
    return sorted(events, key=lambda x: x[0].start_s)


def banner_text(spec, event, level):
    name = spec['banner'][str(event.label)]
    if event.label == spec.get('countLabel') and event.completed_units:
        name += f'（第{event.completed_units}次）'
    target = spec.get('targetNames', {}).get(event.target_id) if event.target_id else None
    if spec.get('showTarget', {}).get(str(event.label)):
        name += f' · {target or "位置未知"}'
    return name


def current(events, t):
    now = [(e, level) for e, level in events if e.start_s <= t < e.end_s]
    order = {'auto': 0, 'candidate': 1, 'manual': 2}
    return min(now, key=lambda x: (order[x[1]], x[0].start_s)) if now else None


def chip_states(spec, events, t):
    """State of each progress chip at time t."""
    states = []
    for chip in spec['chips']:
        if chip.get('manual'):
            states.append('manual')
            continue
        if chip.get('notRecognized'):
            states.append('review')
            continue
        matches = [(e, level) for e, level in events if e.label in chip['labels']
                   and (chip.get('target') is None or e.target_id == chip['target'])]
        if any(e.start_s <= t < e.end_s for e, _ in matches):
            states.append('active')
        elif any(e.end_s <= t and level == 'auto' and e.completed is not False for e, level in matches):
            states.append('done')
        elif any(e.end_s <= t for e, _ in matches):
            states.append('candidate')
        else:
            states.append('idle')
    return states


def draw_hands(draw, results, scale, size):
    w, h = size
    for hand in results.multi_hand_landmarks or []:
        points = [(p.x * w * scale, p.y * h * scale) for p in hand.landmark]
        for a, b in HAND_CONNECTIONS:
            draw.line([points[a], points[b]], fill=(255, 255, 255, 90), width=2)


def draw_frame(frame, t, spec, events, sample, pen, hands_result, fonts):
    h, w = frame.shape[:2]
    scale = spec.get('scale', 1.5)
    base = Image.fromarray(cv2.cvtColor(cv2.resize(frame, (int(w * scale), int(h * scale))), cv2.COLOR_BGR2RGB))
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    W, H = base.size
    big, mid, small, tiny = fonts
    if hands_result is not None:
        draw_hands(d, hands_result, scale, (w, h))
    now = current(events, t)
    if now and sample is not None:
        event, _ = now
        shown = set(spec['objects'].get(str(event.label), []))
        identities = {tuple(box): name for box, name in coupling_identities(sample['predictions'], spec['rules'])}
        for p in sample['predictions']:
            if p['class_name'] not in shown:
                continue
            box = [v * scale for v in p['bbox_xyxy']]
            name = spec['objectNames'].get(p['class_name'], p['class_name'])
            if tuple(p['bbox_xyxy']) in identities:
                name = spec['targetNames'][identities[tuple(p['bbox_xyxy'])]]
            d.rounded_rectangle(box, radius=6, outline=(255, 214, 0, 255), width=3)
            tw = d.textlength(name, font=small) + 12
            d.rounded_rectangle([box[0], box[1] - 28, box[0] + tw, box[1] - 2], radius=5, fill=(255, 214, 0, 230))
            d.text((box[0] + 6, box[1] - 27), name, fill=(20, 20, 20, 255), font=small)
        if pen is not None and str(event.label) in spec['objects']:
            tx, ty = pen['tip'][0] * scale, pen['tip'][1] * scale
            color = (230, 50, 50, 255) if pen['cls'] == 1 else (60, 210, 110, 255)
            d.ellipse([tx - 9, ty - 9, tx + 9, ty + 9], outline=color, width=4)
    # Top banner.
    d.rectangle([0, 0, W, 112], fill=(15, 18, 24, 200))
    if now:
        event, level = now
        d.text((28, 18), banner_text(spec, event, level), fill=(255, 255, 255, 255), font=big)
        badge = LEVEL_TEXT[level]
        bw = d.textlength(badge, font=small) + 24
        d.rounded_rectangle([28, 70, 28 + bw, 100], radius=14, fill=LEVEL_COLOR[level] + (255,))
        d.text((40, 73), badge, fill=(255, 255, 255, 255), font=small)
    else:
        d.text((28, 18), spec.get('idleText', '—'), fill=(170, 175, 185, 255), font=big)
    clock = f'{int(t // 60):02d}:{t % 60:04.1f}'
    d.text((W - d.textlength(clock, font=mid) - 24, 22), clock, fill=(200, 205, 215, 255), font=mid)
    # Bottom progress chips.
    states = chip_states(spec, events, t)
    chips, gap = spec['chips'], 10
    rows = [chips[i:i + spec.get('chipsPerRow', 4)] for i in range(0, len(chips), spec.get('chipsPerRow', 4))]
    top = H - 30 - len(rows) * 62
    d.rectangle([0, top - 46, W, H], fill=(15, 18, 24, 200))
    d.text((24, top - 38), spec['title'], fill=(200, 205, 215, 255), font=small)
    index = 0
    for r, row in enumerate(rows):
        cw = (W - 48 - gap * (len(row) - 1)) / len(row)
        for c, chip in enumerate(row):
            fill, text = CHIP_COLORS[states[index]]
            x0, y0 = 24 + c * (cw + gap), top + r * 62
            d.rounded_rectangle([x0, y0, x0 + cw, y0 + 50], radius=10, fill=fill + (255,))
            label = chip['name'] + {'manual': ' · 人工', 'review': ' · 待复核', 'candidate': ' · 待确认'}.get(states[index], '')
            tw = d.textlength(label, font=small)
            d.text((x0 + (cw - tw) / 2, y0 + 12), label, fill=text + (255,), font=small)
            index += 1
    note = spec.get('note')
    if note:
        d.text((24, H - 26), note, fill=(150, 155, 165, 255), font=tiny)
    return cv2.cvtColor(np.asarray(Image.alpha_composite(base.convert('RGBA'), overlay).convert('RGB')),
                        cv2.COLOR_RGB2BGR)


def nearest(records, times, t, hold):
    i = int(np.searchsorted(times, t + 1e-6)) - 1
    return records[i] if i >= 0 and t - times[i] <= hold else None


def render(spec, video, output, with_hands=True):
    events = load_events(spec)
    samples = [json.loads(l) for l in (ROOT / spec['detections']).read_text(encoding='utf-8').splitlines() if l.strip()]
    samples.sort(key=lambda s: s['source_time_s'])
    sample_times = np.array([s['source_time_s'] for s in samples])
    pens, pen_times = [], np.array([])
    if spec.get('penKeypoints'):
        records = sorted((json.loads(l) for l in (ROOT / spec['penKeypoints']).read_text(encoding='utf-8').splitlines()
                          if l.strip()), key=lambda r: r['source_time_s'])
        pens, pen_times = [r['pen'] for r in records], np.array([r['source_time_s'] for r in records])
    hold = 0.15
    fonts = tuple(ImageFont.truetype(FONT, s) if FONT else ImageFont.load_default() for s in (40, 30, 22, 16))
    hands = None
    if with_hands:
        from utils import HandProcessor
        hands = HandProcessor()
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    fps = cap.get(cv2.CAP_PROP_FPS)
    scale = spec.get('scale', 1.5)
    size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) * scale), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) * scale))
    output.mkdir(parents=True, exist_ok=True)
    writers = [cv2.VideoWriter(str(output / 'demo.webm'), cv2.VideoWriter_fourcc(*'VP80'), fps, size),
               cv2.VideoWriter(str(output / 'demo.mp4'), cv2.VideoWriter_fourcc(*'mp4v'), fps, size)]
    written, previous = 0, -1.0
    try:
        while cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t < spec['start_s']:
                continue
            if t >= spec['end_s']:
                break
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            result = hands.process_frame(frame) if hands else None
            pen = nearest(pens, pen_times, t, hold) if len(pen_times) else None
            image = draw_frame(frame, t, spec, events, nearest(samples, sample_times, t, hold), pen, result, fonts)
            for writer in writers:
                writer.write(image)
            written += 1
    finally:
        cap.release()
        if hands:
            hands.close()
        for writer in writers:
            writer.release()
    return written


def main():
    parser = argparse.ArgumentParser(description='生成工步识别演示视频（简洁版式）')
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--no-hands', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        spec = load_spec(args.spec)
        spec['rules'] = json.loads((ROOT / spec['rulesConfig']).read_text(encoding='utf-8'))
        count = render(spec, args.video, args.output, not args.no_hands)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f'已写入 {count} 帧：{(args.output / "demo.webm").resolve()}')


if __name__ == '__main__':
    main()
