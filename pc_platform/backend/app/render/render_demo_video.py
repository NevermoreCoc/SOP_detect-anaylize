"""Demo video: video with a recognized-step banner, plus a right panel listing every SOP step node.

Everything comes from the platform configuration: the recipe's checks give
the nodes, their names and how they are recognized; the station binding maps
objects to detector classes; recognition_engine turns the video facts into
observations; sop_kernel judges them, re-evaluated each time an observation
finishes. This file only displays and never decides completion. Boxes drawn
for a step are exactly the objects its recognition uses. A development run
may trust some checks (`developmentTrust`), shown as such on screen.
"""
import argparse
import bisect
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.project_config import ROOT
from app.recognition.recognition_engine import build_frames, load_facts, recognize, video_frame_size
from app.recognition.recognition_primitives import identities
from app.analysis.sop_run_view import (EPS, banner_text, build_run, crop_box, current, final_summary, judge, node_boxes,
                          node_for, node_states, node_thumb_source)
from app.video.video_registry import file_sha256, source_for

ATOMS_PATH = ROOT / 'config/atoms/library.v1.json'
FONT = next((f for f in ('C:/Windows/Fonts/msyhbd.ttc', 'C:/Windows/Fonts/msyh.ttc') if Path(f).exists()), None)
NODE_STYLE = {  # state: (status text, accent color)
    'active': ('进行中', (40, 110, 220)), 'done': ('已完成', (34, 150, 85)),
    'candidate': ('候选待确认', (214, 140, 20)), 'idle': ('未检测到', (120, 126, 138)),
    'manual': ('需人工确认', (214, 140, 20)), 'review': ('待复核', (214, 140, 20)),
    'unsupported': ('未识别 · 待复核', (214, 140, 20))}
THUMB_STATES = ('done', 'candidate', 'manual', 'review')
HAND_CONNECTIONS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
                    (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]
PANEL_W, COLUMNS, GAP = 660, 2, 12


def read_json(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))


def load_spec(path):
    spec = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(spec.get('developmentTrust', []), list):
        raise ValueError('developmentTrust 必须是检查项ID列表')
    return spec


def load_run(spec, video):
    recipe, binding = read_json(spec['recipe']), read_json(spec['binding'])
    atoms = json.loads(ATOMS_PATH.read_text(encoding='utf-8'))['atoms']
    source = check_video(video, binding)
    frames = build_frames(load_facts(ROOT / spec['facts'], binding), binding, video_frame_size(video),
                          spec['start_s'], spec['end_s'])
    observations, _ = recognize(frames, recipe, binding, spec.get('developmentTrust', ()), source)
    return build_run(spec, recipe, binding, atoms, observations, source), binding, frames


def make_thumb(image_bgr, found, size):
    """RGB thumbnail of the node's objects (whole frame if none detected), with their boxes."""
    h, w = image_bgr.shape[:2]
    region = crop_box(found, (w, h), size[0] / size[1]) or (0, 0, w, h)
    image = Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(image)
    for b in found:
        d.rectangle(b, outline=(255, 214, 0), width=2)
    return image.crop(region).resize(size)


def draw_hands(draw, results, scale, size):
    w, h = size
    for hand in results.multi_hand_landmarks or []:
        points = [(p.x * w * scale, p.y * h * scale) for p in hand.landmark]
        for a, b in HAND_CONNECTIONS:
            draw.line([points[a], points[b]], fill=(255, 255, 255, 90), width=2)


def draw_video(image_bgr, t, spec, run, frame, hands_result, fonts):
    h, w = image_bgr.shape[:2]
    scale = spec.get('scale', 1.5)
    base = Image.fromarray(cv2.cvtColor(cv2.resize(image_bgr, (int(w * scale), int(h * scale))), cv2.COLOR_BGR2RGB))
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    W = base.size[0]
    big, mid, small, tiny = fonts
    if hands_result is not None:
        draw_hands(d, hands_result, scale, (w, h))
    now = current(run, t)
    if now and frame is not None:
        o, node = now
        named = {}
        for obj in node['objects']:
            if obj in run['identity']:
                named.update(identities(frame, obj, run['identity'][obj]))
        for obj, b in node_boxes(node, frame):
            box = [v * scale for v in b]
            name = run['objectNames'].get(obj, obj)
            if tuple(b) in named:
                name = run['targetNames'].get(named[tuple(b)], name)
            d.rounded_rectangle(box, radius=6, outline=(255, 214, 0, 255), width=3)
            tw = d.textlength(name, font=small) + 12
            d.rounded_rectangle([box[0], box[1] - 28, box[0] + tw, box[1] - 2], radius=5, fill=(255, 214, 0, 230))
            d.text((box[0] + 6, box[1] - 27), name, fill=(20, 20, 20, 255), font=small)
        if node.get('showPen'):
            carrier = next(obj for obj in node['objects'] if frame.objects[obj].get('keypoints'))
            predicted, pen = frame.keypoint(carrier)
            if predicted and pen is not None:
                tx, ty = pen['tip'][0] * scale, pen['tip'][1] * scale
                color = (230, 50, 50, 255) if pen['cls'] == 1 else (60, 210, 110, 255)
                d.ellipse([tx - 9, ty - 9, tx + 9, ty + 9], outline=color, width=4)
    d.rectangle([0, 0, W, 112], fill=(15, 18, 24, 200))
    if now:
        o, node = now
        d.text((28, 18), banner_text(node, o, run['targetNames']), fill=(255, 255, 255, 255), font=big)
        if o['status'] == 'development':
            badge, color = ('开发信任 · 未验收', (34, 160, 90))
        elif o['trusted']:
            badge, color = ('已验收识别', (34, 160, 90))
        else:
            badge, color = ('候选 · 待确认', (214, 140, 20))
        bw = d.textlength(badge, font=small) + 24
        d.rounded_rectangle([28, 70, 28 + bw, 100], radius=14, fill=color + (255,))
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


def node_hint(state, reasons):
    if state == 'review' and reasons:
        reason = reasons[-1].split('：')[-1]
        return reason if len(reason) <= 16 else reason[:15] + '…'
    return {'idle': '本段尚未检测到该工步', 'active': '识别中…', 'manual': '视觉证据不足，由人工确认',
            'unsupported': '工艺未配置识别方式', 'candidate': '候选证据，待确认'}.get(state, '')


def draw_panel(height, spec, run, states, thumbs, reasons, fonts):
    big, mid, small, tiny = fonts
    panel = Image.new('RGB', (PANEL_W, height), (247, 248, 250))
    d = ImageDraw.Draw(panel)
    d.text((20, 20), spec['title'], fill=(25, 30, 40), font=mid)
    done = sum(s == 'done' for s in states)
    pending = sum(s in ('candidate', 'manual', 'review', 'unsupported') for s in states)
    d.text((20, 58), f'共 {len(states)} 个工步节点 · 已完成 {done} · 待确认 {pending} · 未检测到 {states.count("idle")}',
           fill=(110, 116, 128), font=tiny)
    card_w, card_h = node_layout(len(states), height)
    for i, (node, state) in enumerate(zip(run['nodes'], states)):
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
        if thumb is not None and state in THUMB_STATES:
            image, moment = thumb
            panel.paste(image, area[:2])
            stamp = f'{int(moment // 60):02d}:{moment % 60:04.1f}'
            tw = d.textlength(stamp, font=tiny) + 10
            d.rectangle([area[0], area[3] - 24, area[0] + tw, area[3]], fill=(15, 18, 24))
            d.text((area[0] + 5, area[3] - 23), stamp, fill=(255, 255, 255), font=tiny)
        else:
            d.rectangle(area, fill=(241, 243, 246))
            d.text((area[0] + 12, (area[1] + area[3]) / 2 + 2), node_hint(state, reasons[i]), fill=(140, 146, 158),
                   font=tiny)
        sw = d.textlength(text, font=tiny) + 16
        d.rounded_rectangle([area[2] - sw - 6, area[1] + 6, area[2] - 6, area[1] + 32], radius=12, fill=color)
        d.text((area[2] - sw + 2, area[1] + 9), text, fill=(255, 255, 255), font=tiny)
    d.text((20, height - 34), spec.get('note', ''), fill=(140, 146, 158), font=tiny)
    return panel


def nearest(records, times, t, hold):
    i = int(np.searchsorted(times, t + 1e-6)) - 1
    return records[i] if i >= 0 and t - times[i] <= hold else None


def check_video(video, binding):
    """The rendered video must be a registered recording of one of the binding's sources."""
    return source_for(file_sha256(video), binding)


def render(spec, run, frames, video, output, with_hands=True):
    frame_times = np.array([f.time_s for f in frames])
    hold = 0.15
    fonts = tuple(ImageFont.truetype(FONT, s) if FONT else ImageFont.load_default() for s in (40, 30, 22, 17))
    # Every attributed observation gets its key frame captured at its middle.
    moments = {o['id']: (o['start_s'] + o['end_s']) / 2 for o in run['observations'] if o['id'] in run['step']}
    by_id = {o['id']: o for o in run['observations']}
    captured = {}
    hands = None
    if with_hands:
        from app.utils import HandProcessor
        hands = HandProcessor()
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    fps = cap.get(cv2.CAP_PROP_FPS)
    scale = spec.get('scale', 1.5)
    vw, vh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) * scale), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) * scale)
    card_w, card_h = node_layout(len(run['nodes']), vh)
    thumb_size = (card_w - 20, card_h - 60)
    size = (vw + PANEL_W, vh)
    output.mkdir(parents=True, exist_ok=True)
    writers = [cv2.VideoWriter(str(output / 'demo.webm'), cv2.VideoWriter_fourcc(*'VP80'), fps, size),
               cv2.VideoWriter(str(output / 'demo.mp4'), cv2.VideoWriter_fourcc(*'mp4v'), fps, size)]
    written, previous, finished_count, evaluation = 0, -1.0, None, None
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
            ok, image = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            frame = nearest(frames, frame_times, t, hold)
            for oid, moment in moments.items():
                if oid not in captured and t >= moment:
                    node = node_for(run, by_id[oid])
                    captured[oid] = (make_thumb(image, [b for _, b in node_boxes(node, frame)], thumb_size), t)
            # The kernel is re-run only when another observation has finished.
            count = bisect.bisect_right(run['ends'], t + EPS)
            if count != finished_count:
                finished_count, evaluation = count, judge(run, t)
            states = node_states(run, evaluation, t)
            thumbs = {}
            for i, node in enumerate(run['nodes']):
                best = node_thumb_source(node, run, t, captured)
                if best is not None:
                    thumbs[i] = captured[best['id']]
            reasons = [evaluation['step_status'][n['check']]['reasons'] for n in run['nodes']]
            result = hands.process_frame(image) if hands else None
            left = draw_video(image, t, spec, run, frame, result, fonts)
            canvas = Image.new('RGB', size)
            canvas.paste(left, (0, 0))
            canvas.paste(draw_panel(vh, spec, run, states, thumbs, reasons, fonts), (vw, 0))
            out = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)
            for writer in writers:
                writer.write(out)
            written += 1
    finally:
        cap.release()
        if hands:
            hands.close()
        for writer in writers:
            writer.release()
    summary = final_summary(run)
    summary.pop('log')
    summary['developmentTrust'] = spec.get('developmentTrust', [])
    (output / 'judgment.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    (output / 'observations.jsonl').write_text(''.join(json.dumps(o, ensure_ascii=False) + '\n'
                                                       for o in run['observations']), encoding='utf-8', newline='\n')
    return written


def main():
    parser = argparse.ArgumentParser(description='生成工步识别演示视频（左侧视频，右侧工步节点与关键帧；状态由平台判定内核给出）')
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--no-hands', action='store_true')
    parser.add_argument('--start', type=float, help='覆盖配置中的开始时间（用于试渲染一小段）')
    parser.add_argument('--end', type=float, help='覆盖配置中的结束时间')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        spec = load_spec(args.spec)
        spec['start_s'] = spec['start_s'] if args.start is None else args.start
        spec['end_s'] = spec['end_s'] if args.end is None else args.end
        run, binding, frames = load_run(spec, args.video)
        count = render(spec, run, frames, args.video, args.output, not args.no_hands)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f'已写入 {count} 帧：{(args.output / "demo.webm").resolve()}')


if __name__ == '__main__':
    main()
