"""Demo video: video with a recognized-step banner, plus a right panel listing every SOP step node.

Driven by a demo spec (JSON): event sources with an evidence level, banner
names, step nodes and the objects to show per step. A node gets a key-frame
thumbnail once a matching event has finished; nodes never detected stay
visible as "未检测到", unrecognized steps as "待复核", manual-only steps as
"需人工确认". Nodes are never filled from manual labels.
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
NODE_STYLE = {  # state: (status text, accent color)
    'active': ('进行中', (40, 110, 220)), 'done': ('已完成', (34, 150, 85)),
    'candidate': ('候选待确认', (214, 140, 20)), 'idle': ('未检测到', (120, 126, 138)),
    'manual': ('需人工确认', (214, 140, 20)), 'review': ('未识别 · 待复核', (214, 140, 20))}
HAND_CONNECTIONS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
                    (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]
PANEL_W, COLUMNS, GAP = 660, 2, 12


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


def node_events(node, events):
    return [(e, level) for e, level in events if e.label in node['labels']
            and (node.get('target') is None or e.target_id == node['target'])]


def chip_states(spec, events, t):
    """State of each step node at time t."""
    states = []
    for node in spec['chips']:
        if node.get('manual'):
            states.append('manual')
            continue
        if node.get('notRecognized'):
            states.append('review')
            continue
        matches = node_events(node, events)
        if any(e.start_s <= t < e.end_s for e, _ in matches):
            states.append('active')
        elif any(e.end_s <= t and level == 'auto' and e.completed is not False for e, level in matches):
            states.append('done')
        elif any(e.end_s <= t for e, _ in matches):
            states.append('candidate')
        else:
            states.append('idle')
    return states


def key_moment(node, events):
    """Time to capture a node's key frame: the middle of its longest event (the most sustained evidence)."""
    matches = node_events(node, events)
    if not matches:
        return None
    longest = max(matches, key=lambda x: (x[0].end_s - x[0].start_s, -x[0].start_s))[0]
    return (longest.start_s + longest.end_s) / 2


def crop_box(sample, classes, size, aspect, margin=40):
    """Region around the node's objects, padded to the thumbnail aspect; None when none detected."""
    w, h = size
    found = [p['bbox_xyxy'] for p in (sample or {}).get('predictions', []) if p['class_name'] in classes]
    if not found:
        return None
    x0, y0 = min(b[0] for b in found) - margin, min(b[1] for b in found) - margin
    x1, y1 = max(b[2] for b in found) + margin, max(b[3] for b in found) + margin
    cw, ch = x1 - x0, y1 - y0
    if cw / ch < aspect:
        cw = ch * aspect
    else:
        ch = cw / aspect
    cw, ch = min(cw, w), min(ch, h)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = int(min(max(cx - cw / 2, 0), w - cw))
    top = int(min(max(cy - ch / 2, 0), h - ch))
    return left, top, int(left + cw), int(top + ch)


def make_thumb(frame, sample, classes, size):
    """RGB thumbnail of the node's objects (whole frame if none detected), with their boxes."""
    h, w = frame.shape[:2]
    region = crop_box(sample, classes, (w, h), size[0] / size[1]) or (0, 0, w, h)
    image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(image)
    for p in (sample or {}).get('predictions', []):
        if p['class_name'] in classes:
            d.rectangle(p['bbox_xyxy'], outline=(255, 214, 0), width=2)
    return image.crop(region).resize(size)


def draw_hands(draw, results, scale, size):
    w, h = size
    for hand in results.multi_hand_landmarks or []:
        points = [(p.x * w * scale, p.y * h * scale) for p in hand.landmark]
        for a, b in HAND_CONNECTIONS:
            draw.line([points[a], points[b]], fill=(255, 255, 255, 90), width=2)


def draw_video(frame, t, spec, events, sample, pen, hands_result, fonts):
    h, w = frame.shape[:2]
    scale = spec.get('scale', 1.5)
    base = Image.fromarray(cv2.cvtColor(cv2.resize(frame, (int(w * scale), int(h * scale))), cv2.COLOR_BGR2RGB))
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    W = base.size[0]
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
        if pen is not None and event.label in (11, 12, 14):
            tx, ty = pen['tip'][0] * scale, pen['tip'][1] * scale
            color = (230, 50, 50, 255) if pen['cls'] == 1 else (60, 210, 110, 255)
            d.ellipse([tx - 9, ty - 9, tx + 9, ty + 9], outline=color, width=4)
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
    return Image.alpha_composite(base.convert('RGBA'), overlay).convert('RGB')


def node_layout(count, height):
    rows = (count + COLUMNS - 1) // COLUMNS
    card_w = (PANEL_W - 2 * 20 - GAP * (COLUMNS - 1)) // COLUMNS
    card_h = (height - 92 - 44 - GAP * (rows - 1)) // rows
    return card_w, card_h


def draw_panel(height, spec, states, thumbs, fonts):
    big, mid, small, tiny = fonts
    panel = Image.new('RGB', (PANEL_W, height), (247, 248, 250))
    d = ImageDraw.Draw(panel)
    d.text((20, 20), spec['title'], fill=(25, 30, 40), font=mid)
    done = sum(s == 'done' for s in states)
    pending = sum(s in ('candidate', 'manual', 'review') for s in states)
    d.text((20, 58), f'共 {len(states)} 个工步节点 · 已完成 {done} · 待确认 {pending} · 未检测到 {states.count("idle")}',
           fill=(110, 116, 128), font=tiny)
    card_w, card_h = node_layout(len(states), height)
    for i, (node, state) in enumerate(zip(spec['chips'], states)):
        col, row = i % COLUMNS, i // COLUMNS
        x0, y0 = 20 + col * (card_w + GAP), 92 + row * (card_h + GAP)
        text, color = NODE_STYLE[state]
        d.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=10, fill=(255, 255, 255),
                            outline=color if state != 'idle' else (222, 225, 231), width=3 if state == 'active' else 2)
        d.ellipse([x0 + 12, y0 + 13, x0 + 38, y0 + 39], fill=color)
        number = str(i + 1)
        d.text((x0 + 25 - d.textlength(number, font=tiny) / 2, y0 + 16), number, fill=(255, 255, 255), font=tiny)
        d.text((x0 + 46, y0 + 11), node['name'], fill=(25, 30, 40), font=small)
        area = (x0 + 10, y0 + 50, x0 + card_w - 10, y0 + card_h - 10)
        thumb = thumbs.get(i)
        if thumb is not None and state in ('done', 'candidate'):
            image, moment = thumb
            panel.paste(image, area[:2])
            stamp = f'{int(moment // 60):02d}:{moment % 60:04.1f}'
            tw = d.textlength(stamp, font=tiny) + 10
            d.rectangle([area[0], area[3] - 24, area[0] + tw, area[3]], fill=(15, 18, 24))
            d.text((area[0] + 5, area[3] - 23), stamp, fill=(255, 255, 255), font=tiny)
        else:
            hint = {'idle': '本段尚未检测到该工步', 'active': '识别中…', 'manual': '视觉证据不足，由人工确认',
                    'review': '本版本未提供自动识别'}.get(state, '')
            d.rectangle(area, fill=(241, 243, 246))
            d.text((area[0] + 12, (area[1] + area[3]) / 2 + 2), hint, fill=(140, 146, 158), font=tiny)
        sw = d.textlength(text, font=tiny) + 16
        d.rounded_rectangle([area[2] - sw - 6, area[1] + 6, area[2] - 6, area[1] + 32], radius=12, fill=color)
        d.text((area[2] - sw + 2, area[1] + 9), text, fill=(255, 255, 255), font=tiny)
    d.text((20, height - 34), spec.get('note', ''), fill=(140, 146, 158), font=tiny)
    return panel


def nearest(records, times, t, hold):
    i = int(np.searchsorted(times, t + 1e-6)) - 1
    return records[i] if i >= 0 and t - times[i] <= hold else None


def render(spec, video, output, with_hands=True):
    events = load_events(spec)
    samples = [json.loads(l) for l in (ROOT / spec['detections']).read_text(encoding='utf-8').splitlines() if l.strip()]
    for extra in spec.get('extraDetections', []):
        merged = {round(r['source_time_s'], 3): r['predictions'] for r in map(json.loads, (ROOT / extra).read_text(
            encoding='utf-8').splitlines()) if r}
        for sample in samples:
            sample['predictions'] = sample['predictions'] + merged.get(round(sample['source_time_s'], 3), [])
    samples.sort(key=lambda s: s['source_time_s'])
    sample_times = np.array([s['source_time_s'] for s in samples])
    pens, pen_times = [], np.array([])
    if spec.get('penKeypoints'):
        records = sorted((json.loads(l) for l in (ROOT / spec['penKeypoints']).read_text(encoding='utf-8').splitlines()
                          if l.strip()), key=lambda r: r['source_time_s'])
        pens, pen_times = [r['pen'] for r in records], np.array([r['source_time_s'] for r in records])
    hold = 0.15
    fonts = tuple(ImageFont.truetype(FONT, s) if FONT else ImageFont.load_default() for s in (40, 30, 22, 17))
    moments = {i: key_moment(node, events) for i, node in enumerate(spec['chips'])
               if not node.get('manual') and not node.get('notRecognized')}
    thumbs = {}
    hands = None
    if with_hands:
        from utils import HandProcessor
        hands = HandProcessor()
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    fps = cap.get(cv2.CAP_PROP_FPS)
    scale = spec.get('scale', 1.5)
    vw, vh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) * scale), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) * scale)
    card_w, card_h = node_layout(len(spec['chips']), vh)
    thumb_size = (card_w - 20, card_h - 60)
    size = (vw + PANEL_W, vh)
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
            sample = nearest(samples, sample_times, t, hold)
            for i, moment in moments.items():
                if i not in thumbs and moment is not None and t >= moment:
                    node = spec['chips'][i]
                    classes = {c for label in node['labels'] for c in spec['objects'].get(str(label), [])}
                    thumbs[i] = (make_thumb(frame, sample, classes, thumb_size), t)
            result = hands.process_frame(frame) if hands else None
            pen = nearest(pens, pen_times, t, hold) if len(pen_times) else None
            left = draw_video(frame, t, spec, events, sample, pen, result, fonts)
            canvas = Image.new('RGB', size)
            canvas.paste(left, (0, 0))
            canvas.paste(draw_panel(vh, spec, chip_states(spec, events, t), thumbs, fonts), (vw, 0))
            image = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)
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
    parser = argparse.ArgumentParser(description='生成工步识别演示视频（左侧视频，右侧工步节点与关键帧）')
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--no-hands', action='store_true')
    parser.add_argument('--start', type=float, help='覆盖配置中的开始时间（用于试渲染一小段）')
    parser.add_argument('--end', type=float, help='覆盖配置中的结束时间')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        spec = load_spec(args.spec)
        spec['rules'] = json.loads((ROOT / spec['rulesConfig']).read_text(encoding='utf-8'))
        spec['start_s'] = spec['start_s'] if args.start is None else args.start
        spec['end_s'] = spec['end_s'] if args.end is None else args.end
        count = render(spec, args.video, args.output, not args.no_hands)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f'已写入 {count} 帧：{(args.output / "demo.webm").resolve()}')


if __name__ == '__main__':
    main()
