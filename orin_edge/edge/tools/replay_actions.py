"""离线回放“油箱摞跟踪 + 工具动作识别”，可与人工时间线对照。

用途：拿录像验证 edge/recognition/stacks.py 与 tool_actions.py 的效果；不进实时链路，不产生轮记录。
输入：检测结果 jsonl（每行 {"t": 秒, "det": [[类别名, 置信度, [x0,y0,x1,y1]], …]}），没有时用 --weights 从录像现跑；
      工具配置 json（油箱类别、各工具的类别与口径）；可选人工时间线 json。
      给了 --recipe 与 --binding 时，把各段录像按文件名里的时刻接成一批，送判定内核。
输出：各摞与批次事件、作业段，以及对照指标；整批判定结果。指标只说明与该时间线的吻合程度，不等于验收。

python edge/tools/replay_actions.py --config <工具配置> --facts 目录 --truth <时间线> 010500 011000
python edge/tools/replay_actions.py --config <工具配置> --facts 目录 --weights <权重.pt> --videos <录像目录> 010500
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from edge.judging.kernel import compile_recipe, evaluate  # noqa: E402
from edge.records.view import observation_from_dict  # noqa: E402
from edge.recognition.batch_actions import BatchRun, recognise, recognised_checks  # noqa: E402
from edge.recognition.work_steps import scoped_recipe  # noqa: E402
from edge.tools.config import load_library  # noqa: E402

TRUTH_STEP_S = 0.5        # 对照时把时间切成这么长的小格
TRUTH_MERGE_S = 6.0       # 人工时间线里同一工具同一摞、间隔不超过这么久的行并成一次作业


def replay(frames, config, unseen=None):
    """跑完一段连续录像，返回 (事件列表, 作业段列表, 逐帧各摞)；给了 unseen 列表就把疑似时段追加进去。

    作业段里的 position 是该摞当时从上到下的序号（1 起）。
    """
    run = BatchRun(config)
    run.feed(frames)
    segments = run.segments(final=True)
    if unseen is not None:
        unseen += run.unseen
    order = {s['id']: i + 1 for _, stacks in run.history for i, s in enumerate(stacks)
             if len(stacks) == config['stack'].get('expected', len(stacks))}
    return run.events, [{**s, 'position': order.get(s['stack'])} for s in segments], run.history


def truth_actions(rows):
    """人工时间线 → 作业列表：同一工具、同一摞、间隔很短的相邻行并成一次。"""
    out = []
    for r in sorted((r for r in rows if r.get('tool') and r.get('position')), key=lambda r: r['start']):
        last = next((o for o in reversed(out) if o['tool'] == r['tool']), None)
        if last and last['position'] == r['position'] and r['start'] - last['end_s'] <= TRUTH_MERGE_S:
            last['end_s'] = r['end']
        else:
            out.append({'tool': r['tool'], 'position': r['position'], 'start_s': r['start'], 'end_s': r['end']})
    return out


def score(tool, truth, segments):
    """一种工具的对照计数：按时间格与按次两种口径，返回可相加的整数，比例由 rates 计算。

    按次：摞对得上，且重叠时间达到两者中较短一次的一半，算命中；每次作业最多配一段。
    """
    truth = [a for a in truth if a['tool'] == tool]
    found = [s for s in segments if s['tool'] == tool]
    cells = lambda items: {k: a['position'] for a in items   # noqa: E731
                           for k in range(round(a['start_s'] / TRUTH_STEP_S), round(a['end_s'] / TRUTH_STEP_S))}
    a, b = cells(truth), cells(found)
    both = a.keys() & b.keys()
    used, hits = set(), 0
    for x in truth:
        for i, y in enumerate(found):
            shared = min(x['end_s'], y['end_s']) - max(x['start_s'], y['start_s'])
            shorter = min(x['end_s'] - x['start_s'], y['end_s'] - y['start_s'])
            if i not in used and y['position'] == x['position'] and shared >= 0.5 * shorter > 0:
                used.add(i)
                hits += 1
                break
    return {'truthCells': len(a), 'foundCells': len(b), 'bothCells': len(both),
            'sameStackCells': sum(a[k] == b[k] for k in both),
            'truthActions': len(truth), 'foundActions': len(found), 'hitActions': hits}


def rates(c):
    """把 score 的计数换成比例；分母为 0 时给 None，不编造数值。"""
    share = lambda x, y: round(x / y, 3) if y else None   # noqa: E731
    return {'timeRecall': share(c['bothCells'], c['truthCells']), 'timePrecision': share(c['bothCells'], c['foundCells']),
            'stackAccuracy': share(c['sameStackCells'], c['bothCells']),
            'actionRecall': share(c['hitActions'], c['truthActions']),
            'actionPrecision': share(c['hitActions'], c['foundActions'])}


def clip_offset(clip):
    """段名里的时刻（HHMMSS）换成当天秒数，用来把几段录像接到同一条时间轴上。"""
    return int(clip[:2]) * 3600 + int(clip[2:4]) * 60 + int(clip[4:6])


def judge_batch(frames, config, recipe, binding, atoms):
    """一批录像（已接到同一时间轴）→ 内核判定结果。

    只判识别得出的检查项；其余列在返回的 notJudged 里，不当成漏做。
    返回：{'evaluation', 'observations', 'segments', 'notJudged', 'recipe'}。
    """
    scoped, skipped = scoped_recipe(recipe, recognised_checks(config))
    checks = {c['id']: c for card in scoped['cards'] for c in card['checks']}
    source = binding['sources'][0]['id']
    run = BatchRun(config)
    run.feed(frames)
    found = recognise(run, checks, source, config.get('developmentTrust', ()))
    start, end = found['span']
    end = end if end is not None else frames[-1][0]
    evaluation = evaluate(compile_recipe(scoped, binding, atoms), [observation_from_dict(o) for o in found['observations']],
                          source, start, end, closed=True)
    return {'evaluation': evaluation, 'observations': found['observations'], 'segments': found['segments'], 'notJudged': skipped,
            'recipe': scoped}


def print_judgment(result, recipe, binding):
    """把整批判定按“检查项 × 摞”打印出来。"""
    e, names = result['evaluation'], binding['targetNames']
    clock = lambda t: f'{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}'   # noqa: E731
    title = {c['id']: c['title'] for card in recipe['cards'] for c in card['checks']}
    print('== 整批判定：', e['status'])
    for r in e['requirements']:
        when = {}
        for o in e['timeline']:
            if o['step'] == r['label'] and o['decision'] in ('accepted', 'extra'):
                when.setdefault(o['target_id'], []).append(f"{clock(o['start_s'])}+{o['duration_s']:.0f}s")
        print(f"  {title[r['label']]}：" + '；'.join(
            f"{names[t]} {'做了 ' + ' '.join(when.get(t, [])) if t in r['observed_targets'] else '没有完成证据'}"
            for t in r['required_targets']))
    print('  未纳入判定（还不能识别）：', '、'.join(title[c] for c in result['notJudged']))
    for i in e['issues']:
        print('  问题：', i['type'], i['message'], names.get(i.get('target_id'), ''))
    for u in e['uncertain_intervals']:
        print(f"  待复核：{clock(u['start_s'])}～{clock(u['end_s'])} {u['reason']}")


def load_facts(path):
    """读取检测 jsonl，返回 [(t, 检测列表)]。"""
    return [(r['t'], r['det']) for r in map(json.loads, path.read_text(encoding='utf-8').splitlines())]


def detect(video, weights, out, every_s, device):
    """用权重跑一段录像并写成检测 jsonl（顺序解码，不跳帧定位）。"""
    import cv2
    from ultralytics import YOLO
    model, cap = YOLO(str(weights)), cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS)
    every = max(1, round(every_s * fps))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', encoding='utf-8', newline='\n') as f:
        i = 0
        while cap.grab():
            if i % every == 0:
                r = model.predict(cap.retrieve()[1], device=device, imgsz=640, conf=0.1, iou=0.5, max_det=50,
                                  verbose=False)[0]
                f.write(json.dumps({'t': round(i / fps, 3), 'det': [
                    [r.names[int(k)], round(float(c), 3), [round(float(v), 1) for v in b]]
                    for k, c, b in zip(r.boxes.cls, r.boxes.conf, r.boxes.xyxy)]}) + '\n')
            i += 1


def main():
    """命令行入口：逐段回放、打印结果，给了时间线就输出对照指标。"""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('clips', nargs='+', help='录像段名（文件名里能唯一匹配的一部分）')
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--facts', type=Path, required=True, help='检测 jsonl 目录，文件名 det_<段名>.jsonl')
    p.add_argument('--truth', type=Path)
    p.add_argument('--weights', type=Path)
    p.add_argument('--videos', type=Path)
    p.add_argument('--every', type=float, default=0.5, help='现跑检测时的采样间隔（秒）')
    p.add_argument('--device', default='cpu')
    p.add_argument('--recipe', type=Path, help='工艺 json；与 --binding 同时给，就把各段接成一批送内核')
    p.add_argument('--binding', type=Path)
    p.add_argument('--out', type=Path, help='把事件与作业段写成 json')
    a = p.parse_args()
    config = json.loads(a.config.read_text(encoding='utf-8'))
    truth = json.loads(a.truth.read_text(encoding='utf-8'))['rows'] if a.truth else None
    total, saved, batch = {}, {}, []
    for clip in a.clips:
        facts = a.facts / f'det_{clip}.jsonl'
        if not facts.is_file():
            if not (a.weights and a.videos):
                p.error(f'没有 {facts}，需要同时给 --weights 与 --videos 现跑')
            detect(next(a.videos.glob(f'*{clip}*.mkv')), a.weights, facts, a.every, a.device)
        frames = load_facts(facts)
        batch += [(t + clip_offset(clip), d) for t, d in frames] if a.recipe else []
        events, segments, _ = replay(frames, config)
        saved[clip] = {'events': events, 'segments': segments}
        print(f'== {clip}')
        for e in events:
            print('  ', e)
        expected = truth_actions([r for r in truth if r['clip'] == clip]) if truth else []
        line = lambda items, tool: ' '.join(f"{s['start_s']:.0f}-{s['end_s']:.0f}#{s['position']}" for s in items   # noqa: E731
                                            if s['tool'] == tool) or '（无）'
        for tool in config['tools']:
            print(f'  {tool} 识别：{line(segments, tool)}')
            if truth:
                print(f'  {" " * len(tool)} 人工：{line(expected, tool)}')
                counts = score(tool, expected, segments)
                total[tool] = {k: total.get(tool, {}).get(k, 0) + v for k, v in counts.items()}
    for tool, counts in total.items():
        print(tool, rates(counts), counts)
    if a.recipe:
        recipe, binding = (json.loads(f.read_text(encoding='utf-8')) for f in (a.recipe, a.binding))
        result = judge_batch(batch, config, recipe, binding, load_library()['atoms'])
        print_judgment(result, recipe, binding)
        saved['batch'] = {k: result[k] for k in ('evaluation', 'observations', 'notJudged')}
    if a.out:
        a.out.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
