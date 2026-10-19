"""Demo video: video with a recognized-step banner, plus a right panel listing every SOP step node.

Node states come from the platform judgment kernel: the demo spec names a
recipe, a station binding and a label adapter, the run's events are
translated by the same adapter code the platform uses (evidence_adapter),
and sop_kernel judges them, re-evaluated each time an observation finishes.
This file only displays; it never decides completion. Each evidence source
declares whether this development run trusts it. A node gets a key-frame
thumbnail from the longest of its observations finished so far.
"""
import argparse
import bisect
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from evidence_adapter import adapter_errors, event_observation, load_adapter, observation_from_dict
from project_config import ROOT
from sop_analysis import read_events
from sop_kernel import compile_recipe, evaluate, match_steps, recipe_errors
from step6_atoms import coupling_identities

ATOMS_PATH = ROOT / 'config/atoms/library.v1.json'
FONT = next((f for f in ('C:/Windows/Fonts/msyhbd.ttc', 'C:/Windows/Fonts/msyh.ttc') if Path(f).exists()), None)
EPS = 1e-6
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
    for source in spec['sources']:
        if type(source.get('trusted')) is not bool:
            raise ValueError(f"证据来源 {source['path']} 必须声明 trusted（true/false）")
    return spec


def build_run(spec, recipe, binding, adapter, atoms, source_events):
    """Plan, observations and their attribution to recipe checks, all decided by the kernel.

    source_events: one list of label events per spec source, in order.
    """
    errors = recipe_errors(recipe, binding, atoms) + adapter_errors(adapter, recipe, binding)
    if errors:
        raise ValueError('；'.join(errors))
    plan = compile_recipe(recipe, binding, atoms)
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
    unknown = [n['check'] for n in spec['nodes'] if n['check'] not in checks]
    if unknown:
        raise ValueError(f'演示节点引用了工艺中不存在的检查项：{unknown}')
    source = binding['sources'][0]['id']
    observations = []
    for k, (src, events) in enumerate(zip(spec['sources'], source_events)):
        for i, e in enumerate(events):
            if e.label in src['labels'] and spec['start_s'] <= e.start_s < spec['end_s']:
                observations.append(event_observation(e, adapter, binding, source, src.get('note', ''), f's{k}-{i}',
                                                      trusted=src['trusted']))
    observations.sort(key=lambda o: (o['start_s'], o['end_s']))
    run = {'plan': plan, 'checks': checks, 'source': source, 'observations': observations,
           'targetNames': binding.get('targetNames', {}), 'start_s': spec['start_s'], 'end_s': spec['end_s'],
           'cycleStartObserved': spec.get('cycleStartObserved', True)}
    full = judge(run, spec['end_s'], closed=True)
    run['step'] = {e['id']: e['step'] for e in full['log'] if e.get('step')}
    run['ends'] = sorted(o['end_s'] for o in observations)
    # A check is recognizable when some source label can be attributed to it at all.
    run['recognizable'] = set()
    for src in spec['sources']:
        for label in src['labels']:
            mapped = adapter['labels'].get(str(label))
            if mapped:
                options = binding['roles'].get(mapped.get('targetRole'), ())
                run['recognizable'] |= {s.key for s in match_steps(plan, mapped['action'], mapped['subject'], options)}
    return run


def load_run(spec):
    recipe, binding = read_json(spec['recipe']), read_json(spec['binding'])
    atoms = json.loads(ATOMS_PATH.read_text(encoding='utf-8'))['atoms']
    events = [read_events(ROOT / src['path']) for src in spec['sources']]
    return build_run(spec, recipe, binding, load_adapter(ROOT / spec['adapter']), atoms, events), binding


def judge(run, t, closed=False):
    """Kernel evaluation of the observations finished by time t."""
    finished = [observation_from_dict(o) for o in run['observations'] if o['end_s'] <= t + EPS]
    end = max(min(t, run['end_s']), run['start_s'] + 1e-3)
    return evaluate(run['plan'], finished, run['source'], run['start_s'], end, closed, run['cycleStartObserved'])


def obs_target(o):
    options = o.get('targetOptions') or []
    return o['target'] or (options[0] if len(options) == 1 else None)


def node_observations(node, run):
    return [o for o in run['observations'] if run['step'].get(o['id']) == node['check']
            and (node.get('target') is None or obs_target(o) == node['target'])]


def node_states(spec, run, evaluation, t):
    """Display state of each node at time t, from the kernel's evaluation."""
    states = []
    for node in spec['nodes']:
        key, check = node['check'], run['checks'][node['check']]
        mine = node_observations(node, run)
        finished = [o for o in mine if o['end_s'] <= t + EPS]
        status = evaluation['step_status'][key]['status']
        if node.get('target'):
            req = next(r for r in evaluation['requirements'] if r['label'] == key)
            done = node['target'] in req['observed_targets']
        else:
            done = status == 'complete'
        if any(o['start_s'] <= t < o['end_s'] for o in mine):
            states.append('active')
        elif done:
            states.append('done')
        elif 'manual' in check.get('evidenceSources', ()):
            states.append('manual')
        elif status in ('review', 'partial') and any(o['trusted'] for o in finished):
            states.append('review')
        elif finished:
            states.append('candidate')
        elif key not in run['recognizable']:
            states.append('unsupported')
        else:
            states.append('idle')
    return states


def node_for(spec, run, o):
    """The node an observation is shown under (exact target first, else the check's first node)."""
    step = run['step'].get(o['id'])
    nodes = [n for n in spec['nodes'] if n['check'] == step]
    return next((n for n in nodes if n.get('target') == obs_target(o)), nodes[0] if nodes else None)


def current(spec, run, t):
    """The in-progress attributed observation to show in the banner: trusted first, then earliest."""
    now = [o for o in run['observations'] if o['start_s'] <= t < o['end_s'] and o['id'] in run['step']]
    if not now:
        return None
    o = min(now, key=lambda o: (not o['trusted'], o['start_s']))
    node = node_for(spec, run, o)
    return (o, node) if node else None


def banner_text(node, o, target_names):
    name = node.get('banner', node['name'])
    if node.get('showCount') and o.get('units'):
        name += f"（第{o['units']}次）"
    if node.get('showTarget'):
        target = obs_target(o)
        name += f" · {target_names.get(target, target) if target else '位置未知'}"
    return name


def node_thumb_source(node, run, t, captured):
    """The longest finished observation of this node that already has a captured frame."""
    finished = [o for o in node_observations(node, run) if o['end_s'] <= t + EPS and o['id'] in captured]
    return max(finished, key=lambda o: (o['end_s'] - o['start_s'], -o['start_s']), default=None)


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


def draw_video(frame, t, spec, run, sample, pen, hands_result, fonts):
    h, w = frame.shape[:2]
    scale = spec.get('scale', 1.5)
    base = Image.fromarray(cv2.cvtColor(cv2.resize(frame, (int(w * scale), int(h * scale))), cv2.COLOR_BGR2RGB))
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    W = base.size[0]
    big, mid, small, tiny = fonts
    if hands_result is not None:
        draw_hands(d, hands_result, scale, (w, h))
    now = current(spec, run, t)
    if now and sample is not None:
        o, node = now
        shown = set(node.get('objects', []))
        identities = {tuple(box): name for box, name in coupling_identities(sample['predictions'], spec['rules'])}
        for p in sample['predictions']:
            if p['class_name'] not in shown:
                continue
            box = [v * scale for v in p['bbox_xyxy']]
            name = spec['objectNames'].get(p['class_name'], p['class_name'])
            if tuple(p['bbox_xyxy']) in identities:
                name = run['targetNames'].get(identities[tuple(p['bbox_xyxy'])], name)
            d.rounded_rectangle(box, radius=6, outline=(255, 214, 0, 255), width=3)
            tw = d.textlength(name, font=small) + 12
            d.rounded_rectangle([box[0], box[1] - 28, box[0] + tw, box[1] - 2], radius=5, fill=(255, 214, 0, 230))
            d.text((box[0] + 6, box[1] - 27), name, fill=(20, 20, 20, 255), font=small)
        if pen is not None and node.get('showPen'):
            tx, ty = pen['tip'][0] * scale, pen['tip'][1] * scale
            color = (230, 50, 50, 255) if pen['cls'] == 1 else (60, 210, 110, 255)
            d.ellipse([tx - 9, ty - 9, tx + 9, ty + 9], outline=color, width=4)
    d.rectangle([0, 0, W, 112], fill=(15, 18, 24, 200))
    if now:
        o, node = now
        d.text((28, 18), banner_text(node, o, run['targetNames']), fill=(255, 255, 255, 255), font=big)
        badge, color = ('自动识别', (34, 160, 90)) if o['trusted'] else ('候选 · 待确认', (214, 140, 20))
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
            'unsupported': '本版本未提供自动识别', 'candidate': '候选证据，待确认'}.get(state, '')


def draw_panel(height, spec, states, thumbs, reasons, fonts):
    big, mid, small, tiny = fonts
    panel = Image.new('RGB', (PANEL_W, height), (247, 248, 250))
    d = ImageDraw.Draw(panel)
    d.text((20, 20), spec['title'], fill=(25, 30, 40), font=mid)
    done = sum(s == 'done' for s in states)
    pending = sum(s in ('candidate', 'manual', 'review', 'unsupported') for s in states)
    d.text((20, 58), f'共 {len(states)} 个工步节点 · 已完成 {done} · 待确认 {pending} · 未检测到 {states.count("idle")}',
           fill=(110, 116, 128), font=tiny)
    card_w, card_h = node_layout(len(states), height)
    for i, (node, state) in enumerate(zip(spec['nodes'], states)):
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
    """The rendered video must be the recording the station binding names."""
    digest = hashlib.sha256()
    with Path(video).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    expected = binding['sources'][0].get('videoSha256')
    if expected and digest.hexdigest() != expected:
        raise ValueError('视频与工位绑定登记的录像指纹不一致')


def render(spec, run, video, output, with_hands=True):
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
    # Every attributed observation gets its key frame captured at its middle.
    moments = {o['id']: (o['start_s'] + o['end_s']) / 2 for o in run['observations'] if o['id'] in run['step']}
    captured = {}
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
    card_w, card_h = node_layout(len(spec['nodes']), vh)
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
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            sample = nearest(samples, sample_times, t, hold)
            for oid, moment in moments.items():
                if oid not in captured and t >= moment:
                    o = next(x for x in run['observations'] if x['id'] == oid)
                    node = node_for(spec, run, o)
                    captured[oid] = (make_thumb(frame, sample, set(node.get('objects', [])), thumb_size), t)
            # The kernel is re-run only when another observation has finished.
            count = bisect.bisect_right(run['ends'], t + EPS)
            if count != finished_count:
                finished_count, evaluation = count, judge(run, t)
            states = node_states(spec, run, evaluation, t)
            thumbs = {}
            for i, node in enumerate(spec['nodes']):
                best = node_thumb_source(node, run, t, captured)
                if best is not None:
                    thumbs[i] = captured[best['id']]
            reasons = [evaluation['step_status'][n['check']]['reasons'] for n in spec['nodes']]
            result = hands.process_frame(frame) if hands else None
            pen = nearest(pens, pen_times, t, hold) if len(pen_times) else None
            left = draw_video(frame, t, spec, run, sample, pen, result, fonts)
            canvas = Image.new('RGB', size)
            canvas.paste(left, (0, 0))
            canvas.paste(draw_panel(vh, spec, states, thumbs, reasons, fonts), (vw, 0))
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
    final = judge(run, spec['end_s'], closed=True)
    summary = {'status': final['status'], 'snapshot': final['plan'],
               'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                          'kernelStatus': final['step_status'][n['check']]}
                         for n, s in zip(spec['nodes'], node_states(spec, run, final, spec['end_s']))],
               'issues': final['issues'], 'rework': final['rework']}
    (output / 'judgment.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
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
        spec['rules'] = read_json(spec['rulesConfig'])
        spec['start_s'] = spec['start_s'] if args.start is None else args.start
        spec['end_s'] = spec['end_s'] if args.end is None else args.end
        run, binding = load_run(spec)
        check_video(args.video, binding)
        count = render(spec, run, args.video, args.output, not args.no_hands)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    print(f'已写入 {count} 帧：{(args.output / "demo.webm").resolve()}')


if __name__ == '__main__':
    main()
