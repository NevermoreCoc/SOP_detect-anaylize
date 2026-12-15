"""Choose each check's timing settings (exit debounce, vote, hold while hidden) against a saved truth timeline.

For every recognized check, every combination in the grid is run on the
cached facts of a finished platform run, other checks unchanged, and scored
against the truth: F1 of recognized completions (hits, misses, extras), then
the median completion-time error, then fewer settings. A setting is
recommended only when it beats the check's current one; otherwise the check is
left as it is. The result is a report and a recipe draft for the editor,
to be checked with a regression comparison before publishing. Tuned on the
same recording it is scored on: a development result, not acceptance.

    .\\.venv\\Scripts\\python.exe tune_recognition.py --run 20261020-095353-58ab --output outputs/tuning_20261110
"""
import argparse
import copy
import itertools
import json
from pathlib import Path

import app.video.truth_timeline as truth_timeline
from app.storage import Store
from app.recognition.recognition_engine import TIMING, build_frames, load_facts, recognize
from app.project_config import ROOT

GRID = {'exitDebounceFrames': (None, 3, 5, 8), 'voteFrames': (None, 3, 5), 'holdOccludedFrames': (None, 5, 10, 20)}


def settings_grid(grid=GRID):
    keys = list(grid)
    for values in itertools.product(*(grid[k] for k in keys)):
        yield {k: v for k, v in zip(keys, values) if v is not None}


def checks_of(recipe):
    return {c['id']: c for card in recipe['cards'] for c in card['checks']}


def with_settings(recipe, check_id, settings):
    """The recipe with one check's timing settings replaced (other recognition settings kept)."""
    out = copy.deepcopy(recipe)
    r = checks_of(out)[check_id]['recognition']
    for key in TIMING:
        r.pop(key, None)
    r.update(settings)
    return out


def score(rows, observations, window, check):
    """Truth comparison of one check: matched, truth, detected, F1, median completion error."""
    result = truth_timeline.compare(rows, [o for o in observations if o['check'] == check], window)
    mine = result['perCheck'].get(check, {'truth': 0, 'detected': 0, 'matched': 0, 'medianError_s': None})
    truth, detected, matched = mine['truth'], mine['detected'], mine['matched']
    f1 = 2 * matched / (truth + detected) if truth + detected else None
    return {'truth': truth, 'detected': detected, 'matched': matched, 'f1': f1, 'medianError_s': mine['medianError_s']}


def rank(entry):
    """Higher is better: F1, then a smaller median error, then fewer settings."""
    s = entry['score']
    return (s['f1'] if s['f1'] is not None else -1, -(s['medianError_s'] if s['medianError_s'] is not None else 1e9),
            -len(entry['settings']))


def tune_check(frames, recipe, binding, rows, window, check_id, run_recognize=recognize, grid=GRID, trust=()):
    current = {k: v for k, v in checks_of(recipe)[check_id]['recognition'].items() if k in TIMING}
    tried = []
    for settings in settings_grid(grid):
        observations, _ = run_recognize(frames, with_settings(recipe, check_id, settings), binding, trust)
        tried.append({'settings': settings, 'score': score(rows, observations, window, check_id)})
    base = next((t for t in tried if t['settings'] == current), None)
    if base is None:
        observations, _ = run_recognize(frames, recipe, binding, trust)
        base = {'settings': current, 'score': score(rows, observations, window, check_id)}
    best = max(tried, key=rank)
    improves = best['score']['truth'] > 0 and rank(best)[:2] > rank(base)[:2]
    return {'check': check_id, 'current': base, 'best': best, 'recommend': best['settings'] if improves else None,
            'tried': sorted(tried, key=rank, reverse=True)[:5]}


def tune(frames, recipe, binding, rows, window, run_recognize=recognize, grid=GRID, trust=()):
    results = [tune_check(frames, recipe, binding, rows, window, c['id'], run_recognize, grid, trust)
               for c in checks_of(recipe).values() if c.get('recognition')]
    draft = copy.deepcopy(recipe)
    for r in results:
        if r['recommend'] is not None:
            draft = with_settings(draft, r['check'], r['recommend'])
    return results, draft


def describe(settings):
    names = {'exitDebounceFrames': '离开', 'voteFrames': '投票', 'holdOccludedFrames': '被挡保持'}
    return '，'.join(f'{names[k]} {v} 帧' for k, v in settings.items()) or '不设'


def write_report(results, meta, output):
    output.mkdir(parents=True, exist_ok=True)
    fmt = lambda s: (f"命中 {s['matched']}/{s['truth']} · 识别 {s['detected']} · F1 {s['f1']:.2f}" if s['f1'] is not None  # noqa: E731
                     else '没有真值也没有识别') + (f" · 误差中位 {s['medianError_s']:.2f} 秒" if s['medianError_s'] is not None else '')
    lines = ['# 识别时序参数调优（开发诊断）', '',
             f"运行 {meta['run']} · 录像用途：{meta['purpose']} · 真值 v{meta['truthVersion']}（{meta['truthBy']}）· "
             f"时间段 {meta['window']['start_s']}–{meta['window']['end_s']} 秒", '',
             '每个检查项单独试遍网格，其他检查项不变；按真值打分（F1，再看完成时刻误差，再看设置越少越好）。'
             '只在比现在更好时才推荐。在同一段录像上调、在同一段录像上打分，只是开发诊断，不是验收。', '',
             '| 检查项 | 现在 | 现在的得分 | 推荐 | 推荐的得分 |', '|---|---|---|---|---|']
    for r in results:
        lines.append(f"| {r['check']} | {describe(r['current']['settings'])} | {fmt(r['current']['score'])} | "
                     f"{describe(r['recommend']) if r['recommend'] is not None else '保持不变'} | "
                     f"{fmt(r['best']['score']) if r['recommend'] is not None else '—'} |")
    lines += ['', f"推荐改动 {sum(r['recommend'] is not None for r in results)} 项。草稿在 `draft_recipe.json`：放进工艺草稿后，"
                  '先做回归对比，再决定是否发布。']
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    (output / 'results.json').write_text(json.dumps({'meta': meta, 'results': results}, ensure_ascii=False, indent=2) + '\n',
                                         encoding='utf-8', newline='\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--run', required=True, help='已完成的平台运行编号（用它的配置快照和画面信息缓存）')
    parser.add_argument('--data', type=Path, default=ROOT / 'platform_data', help='平台数据目录')
    parser.add_argument('--truth', type=Path, default=ROOT / 'data/truth', help='真值目录')
    parser.add_argument('--truth-version', type=int)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    store = Store(args.data)
    run = store.read_run(args.run)
    if run['status'] != 'done':
        raise SystemExit('运行还没有完成')
    truth = truth_timeline.TruthStore(args.truth).read(run['video']['sha256'], run['recipe']['id'], args.truth_version)
    if truth is None:
        raise SystemExit('这段录像还没有保存过真值：先在回放页“真值修正”里保存一版')
    recipe, binding, window = run['recipe'], run['binding'], run['window']
    frames = build_frames(load_facts(ROOT / run['factsDir'], binding), binding, (run['video']['width'], run['video']['height']),
                          window['start_s'], window['end_s'])
    results, draft = tune(frames, recipe, binding, truth['rows'], window, trust=run['developmentTrust'])
    meta = {'run': args.run, 'purpose': run['video'].get('purpose') or '未标', 'truthVersion': truth['version'],
            'truthBy': truth.get('by'), 'window': window}
    write_report(results, meta, args.output)
    draft = {k: v for k, v in draft.items() if k not in ('published',)}
    (args.output / 'draft_recipe.json').write_text(json.dumps(draft, ensure_ascii=False, indent=2) + '\n',
                                                   encoding='utf-8', newline='\n')
    for r in results:
        print(f"{r['check']}: {describe(r['current']['settings'])} → "
              f"{describe(r['recommend']) if r['recommend'] is not None else '保持不变'}")


if __name__ == '__main__':
    main()
