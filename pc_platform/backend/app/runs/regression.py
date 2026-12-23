"""Regression comparison: the published configs and a candidate run side by side on a fixed regression set.

Ultralytics' release advice (run the incumbent and the candidate on a fixed
regression set; shadow new decision logic before it takes effect) on top of
run_compare. A draft candidate runs as a shadow run: same pipeline and
cache, never confirmed, never a result of record. Published versions run
as ordinary runs, and a finished run with the same settings is reused.

    data/regression_set.json              the cases (in git): recording, window, recipe, binding
    platform_data/regressions/<id>/       regression.json (what was compared) + report.json (when finished)
"""
import datetime
import json
import secrets
from pathlib import Path

import app.configs as sop_configs
from app.project_config import ROOT
from app.runs import compare as run_compare
from app.storage import read_json, read_jsonl, write_json

SET_PATH = ROOT / 'data/regression_set.json'
SCHEMA = 'sop.regression_set.v1'
ACTIVE = ('queued', 'running')


def load_set(path=SET_PATH):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('schemaVersion') != SCHEMA:
        raise ValueError('回归集格式不支持')
    ids = [c['id'] for c in data['cases']]
    if len(ids) != len(set(ids)):
        raise ValueError('回归集用例编号重复')
    return data


def cases_for(regression_set, recipe_id):
    cases = [c for c in regression_set['cases'] if c['recipeId'] == recipe_id]
    if not cases:
        raise ValueError(f'回归集里没有工艺 {recipe_id} 的用例')
    return cases


def content(config):
    return {k: v for k, v in config.items() if k not in ('version', 'published')}


def _matches(run, case, recipe, binding):
    return (not run.get('shadow') and run['status'] in ('done',) + ACTIVE
            and run['recipe']['id'] == recipe['id'] and run['recipe']['version'] == recipe['version']
            and run['binding']['id'] == binding['id'] and run['binding']['version'] == binding['version']
            and run['video']['sha256'] == case['videoSha256']
            and run['window'] == {'start_s': float(case['start_s']), 'end_s': float(case['end_s'])}
            and run.get('intervalS') == case.get('intervalS', 0.1)
            and run.get('cycleStartObserved') == case.get('cycleStartObserved', True)
            and not run.get('developmentTrust'))


def published_run(store, case, recipe, binding, queue_run):
    """A finished or pending run of these published versions with the case's settings, else a new one."""
    found = next((r for r in store.list_runs() if _matches(r, case, recipe, binding)), None)
    if found is not None:
        return found['id'], False
    return queue_run(recipe, binding, None)['id'], True


class Regressions:
    def __init__(self, root):
        self.root = Path(root) / 'regressions'
        self.root.mkdir(parents=True, exist_ok=True)

    def folder(self, regression_id):
        if not regression_id or any(c in regression_id for c in '/\\.'):
            raise ValueError('无效的对比编号')
        folder = self.root / regression_id
        if not (folder / 'regression.json').exists():
            raise KeyError(regression_id)
        return folder

    def create(self, record):
        regression_id = f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        (self.root / regression_id).mkdir()
        record = {'id': regression_id, 'createdAt': datetime.datetime.now().isoformat(timespec='seconds'), **record}
        write_json(self.root / regression_id / 'regression.json', record)
        return record

    def get(self, regression_id):
        return read_json(self.folder(regression_id) / 'regression.json')

    def list(self):
        found = [read_json(p) for p in self.root.glob('*/regression.json')]
        return sorted(found, key=lambda r: r['createdAt'] + r['id'], reverse=True)

    def report_path(self, regression_id):
        return self.folder(regression_id) / 'report.json'


def start(regressions, store, regression_set, recipe_id, baseline, candidate, by, queue_run, configs=sop_configs.CONFIG_ROOT):
    """Queue the runs a comparison needs and record it.

    baseline / candidate: (recipe, binding, label). A candidate with a label
    marked as draft runs as a shadow run. queue_run(recipe, binding, shadow, case) queues one run.
    """
    if not str(by).strip():
        raise ValueError('请填写发起人')
    base_recipe, base_binding, base_label = baseline
    cand_recipe, cand_binding, cand_label, cand_draft = candidate
    if content(base_recipe) == content(cand_recipe) and content(base_binding) == content(cand_binding):
        raise ValueError('候选配置与基准完全相同，没有可对比的改动')
    cases = []
    for case in cases_for(regression_set, recipe_id):
        if case['bindingId'] not in (base_binding['id'], cand_binding['id']):
            continue
        queue = lambda r, b, shadow, case=case: queue_run(r, b, shadow, case)  # noqa: E731
        a, a_new = published_run(store, case, base_recipe, base_binding, queue)
        if cand_draft:
            b, b_new = queue(cand_recipe, cand_binding, {'label': cand_label, 'basis': base_label})['id'], True
        else:
            b, b_new = published_run(store, case, cand_recipe, cand_binding, queue)
        cases.append({'case': case, 'baselineRun': a, 'candidateRun': b, 'reused': [not a_new, not b_new]})
    if not cases:
        raise ValueError('回归集里没有这个工位绑定的用例')
    return regressions.create({'by': str(by).strip(), 'recipeId': recipe_id,
                               'baseline': {'label': base_label, 'recipeVersion': base_recipe.get('version'),
                                            'bindingId': base_binding['id'], 'bindingVersion': base_binding.get('version')},
                               'candidate': {'label': cand_label, 'draft': bool(cand_draft),
                                             'recipeVersion': None if cand_draft else cand_recipe.get('version'),
                                             'bindingId': cand_binding['id'],
                                             'bindingVersion': None if cand_draft else cand_binding.get('version')},
                               'cases': cases})


def side(store, run_id, judge):
    run = store.read_run(run_id)
    folder = store.run_dir(run_id)
    frames = folder / 'frame_states.json'
    return {'run': run, 'judgment': judge(store, run_id), 'observations': read_jsonl(folder / 'observations.jsonl'),
            'frames': read_json(frames) if frames.exists() else None}


def compare_runs(store, a, b, judge):
    for run_id in (a, b):
        if store.read_run(run_id)['status'] != 'done':
            raise ValueError(f'运行 {run_id} 还没有完成')
    return run_compare.compare(side(store, a, judge), side(store, b, judge))


def _run_or_none(store, run_id):
    try:
        return store.read_run(run_id)
    except KeyError:
        return None


def report(regressions, store, regression_id, judge):
    """Each case's runs and, once both finished, their comparison; cached once every case is compared.

    A failed run can be retried, so a failure is reported but never cached.
    A deleted run is reported as missing instead of breaking the whole list.
    """
    path = regressions.report_path(regression_id)
    if path.exists():
        return read_json(path)
    record = regressions.get(regression_id)
    out = []
    for item in record['cases']:
        runs = {k: _run_or_none(store, item[k]) for k in ('baselineRun', 'candidateRun')}
        row = {**item, 'status': {k: ({f: r.get(f) for f in ('status', 'stage', 'progress', 'error')} if r
                                       else {'status': 'missing'}) for k, r in runs.items()}}
        if any(r is None for r in runs.values()):
            row['missing'] = True
        states = {r['status'] for r in runs.values() if r is not None}
        if len(states) == 1 and states == {'done'} and not row.get('missing'):
            row['comparison'] = compare_runs(store, item['baselineRun'], item['candidateRun'], judge)
        elif 'failed' in states or row.get('missing'):
            row['failed'] = True
        out.append(row)
    finished = all('comparison' in row for row in out)
    result = {**record, 'cases': out, 'finished': finished, 'failed': any(row.get('failed') for row in out),
              'missing': any(row.get('missing') for row in out)}
    if finished:
        write_json(path, result)
    return result


def summary_line(result):
    """One line for the list: how far it got and how much changed."""
    done = [c for c in result['cases'] if c.get('comparison')]
    if result.get('missing'):
        return '有运行记录已删除，无法继续对比'
    if result.get('failed'):
        return '有运行失败，可在“运行与回放”里重试'
    if not result['finished']:
        return f"进行中：{len(done)}/{len(result['cases'])} 个用例完成"
    summaries = [c['comparison']['summary'] for c in done]
    if all(s['identical'] for s in summaries):
        return '结果完全一致'
    total = lambda key: sum(s[key] for s in summaries)  # noqa: E731
    parts = [f"{total('verdictChanged')} 个用例整体结论变化" if total('verdictChanged') else '',
             f"{total('nodesChanged')} 个检查项变化" if total('nodesChanged') else '检查项结论不变',
             f"识别片段 {total('observationsOnlyA') + total('observationsOnlyB')} 处不同"
             if total('observationsOnlyA') + total('observationsOnlyB') else '']
    return '，'.join(p for p in parts if p)
