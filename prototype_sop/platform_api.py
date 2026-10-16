"""Platform prototype API: recipes, bindings and evidence go through the one Python kernel.

The page only edits and displays. Validation, judgment, label→atom adaptation
and demo fixtures live here so no rule is implemented twice. Read-only towards
existing recordings, labels and model files.
"""
import csv
import json
from pathlib import Path

from sop_kernel import Observation, compile_recipe, evaluate, recipe_errors

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
ATOMS_PATH = PROJECT / 'config/atoms/library.v1.json'
ADAPTERS = PROJECT / 'config/adapters'
REFERENCE = PROJECT / 'outputs/paint_action_review_20261014_01/reference'
CANDIDATES = PROJECT / 'outputs/paint_temporal_trial_20261014_01/candidate_events.csv'
# Revision v2: 313.0–319.6 s was tail-poking the can, not dipping (user, 2026-10-16).
REVIEWED = PROJECT / 'data/step6_reference_v2/reviewed_events.csv'
MODES = {'manual_reference': ('oil_tank_labels.v1.json', REVIEWED, '本轮人工复核'),
         'lstm_candidate': ('paint_step6_lstm.v1.json', CANDIDATES, 'LSTM候选')}


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def library():
    return read_json(ATOMS_PATH)


def validate(recipe, binding):
    return recipe_errors(recipe, binding, library()['atoms'])


def observation_from_dict(d):
    return Observation(
        source=d['source'], start_s=float(d['start_s']), end_s=float(d['end_s']), action=d.get('action'),
        subject=d.get('subject'), target=d.get('target'), trusted=bool(d.get('trusted', True)),
        idle=bool(d.get('idle', False)), status=d.get('status', 'manual'), confidence=d.get('confidence'),
        completed=d.get('completed'), units=d.get('units'), provider=d.get('provider', ''),
        measurement=d.get('measurement'), id=d.get('id'))


def evaluate_run(recipe, binding, run, observations):
    """Judge a run against the recipe/binding snapshot fixed when it started."""
    atoms = library()['atoms']
    plan = compile_recipe(recipe, binding, atoms)
    if run['source'] not in plan.sources:
        raise ValueError('本轮的证据来源不属于该工位绑定')
    end_s = run.get('end_s')
    observed = [observation_from_dict(o) for o in observations]
    if end_s is None:
        # An open replay is judged up to the latest evidence received.
        end_s = max([o.end_s for o in observed] + [run['start_s'] + 1e-3])
    result = evaluate(plan, observed, run['source'], run['start_s'], end_s, bool(run.get('closed')),
                      run.get('cycleStartObserved', True))
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
    reqs = {r['label']: r for r in result['requirements']}
    cards = []
    for card in recipe['cards']:
        items = []
        for c in card['checks']:
            r, s = reqs[c['id']], result['step_status'][c['id']]
            items.append({'id': c['id'], 'atom': c['atom'], 'requirement': c['requirement'],
                          'targets': binding['roles'][c['targets']], 'covered': r['observed_targets'],
                          'units': r['observed_units'] or 0, 'status': s['status'], 'reasons': s['reasons']})
        statuses = [i['status'] for i in items]
        status = next((k for k in ('review', 'unknown', 'partial', 'missing', 'waiting') if k in statuses), 'complete')
        if status == 'missing' and 'partial' in statuses:
            status = 'partial'
        cards.append({'id': card['id'], 'status': status, 'checks': items})
    log = []
    for entry in result['log']:
        log.append({**entry, 'checkId': entry.get('step') if entry.get('step') in checks else None})
    return {'status': result['status'], 'complete': result['status'] == 'PASS', 'cards': cards, 'log': log,
            'issues': result['issues'], 'uncertain': result['uncertain_intervals'], 'rework': result['rework'],
            'toleratedGaps': result['tolerated_gaps'], 'window': {'start_s': run['start_s'], 'end_s': end_s},
            'snapshot': {'recipeId': recipe['id'], 'recipeVersion': recipe['version'],
                         'bindingId': binding['id'], 'bindingVersion': binding['version']}}


def _checks(recipe):
    return [c for card in recipe['cards'] for c in card['checks']]


def simulate(recipe, binding, case='normal'):
    """Synthetic, fully observed demo stream (not model output). Rules are not re-implemented here."""
    errors = validate(recipe, binding)
    if errors:
        raise ValueError('；'.join(errors))
    source = binding['sources'][0]['id']
    checks = _checks(recipe)
    pending = []
    for c in checks:
        targets = binding['roles'][c['targets']]
        for target in targets if c['requirement']['type'] == 'coverage' else targets[:1]:
            pending.append((c, target))
    order = []
    while pending:
        # Any order that respects declared prerequisites; this only orders the fixture.
        index = next((i for i, (c, t) in enumerate(pending) if all(
            not any(q[0]['id'] in dep['from'] and (dep['scope'] == 'all' or q[1] == t) for q in pending)
            for dep in c.get('requires', []))), None)
        if index is None:
            raise ValueError('无法生成演示事件：依赖存在环路')
        order.append(pending.pop(index))
    observations, t = [], 2.0
    for n, (c, target) in enumerate(order, 1):
        units = c['requirement'].get('count') if c['requirement']['type'] == 'count' else None
        measurement = c.get('measurement')
        observations.append({
            'id': f'event-{n}', 'source': source, 'start_s': t, 'end_s': t + 1, 'action': c['atom'],
            'subject': c['subject'], 'target': target, 'completed': True, 'units': units, 'provider': '演示输入',
            'status': 'manual', 'fixtureCheckId': c['id'],
            **({'measurement': {'verification': 'manual', 'value': measurement['value']}} if measurement else {})})
        t += 2
    marks = [o for o in observations if o['action'] == 'surface.mark']
    if case == 'repeat' and len(marks) > 1:
        marks[-1]['target'] = marks[0]['target']
    elif case == 'unknown' and marks:
        marks[-1].update(target=None, trusted=False, status='predicted', provider='模型候选', completed=None)
    elif case == 'missing':
        dependent = next((c for c in checks if c['atom'] == 'surface.mark' and c.get('requires')), None) or next(
            (c for c in checks if c.get('requires')), None)
        if dependent:
            missing_id = dependent['requires'][0]['from'][0]
            observations = [o for o in observations if o['fixtureCheckId'] != missing_id]
    elif case == 'early' and marks:
        marks[0].update(start_s=0.2, end_s=0.7)
    elif case == 'rework' and marks:
        observations.append({**marks[0], 'id': 'event-early', 'start_s': 0.2, 'end_s': 0.7})
    end = t + 1
    # Idle evidence fills every gap so the fixture is fully observed and absence
    # means "not done"; it never overlaps an action or candidate.
    cursor = 0.0
    for n, o in enumerate(sorted(observations, key=lambda o: o['start_s'])):
        if o['start_s'] > cursor:
            observations.append({'id': f'idle-{n}', 'source': source, 'start_s': cursor, 'end_s': o['start_s'],
                                 'action': None, 'idle': True, 'provider': '演示输入', 'status': 'manual'})
        cursor = max(cursor, o['end_s'])
    observations.append({'id': 'idle-end', 'source': source, 'start_s': cursor, 'end_s': end, 'action': None,
                         'idle': True, 'provider': '演示输入', 'status': 'manual'})
    observations.sort(key=lambda o: (o['end_s'], o['start_s']))
    return {'run': {'source': source, 'start_s': 0, 'end_s': end, 'kind': 'simulation'}, 'observations': observations}


def reference(binding, mode):
    """Adapt this recording's saved review/model outputs; the adapter owns model label IDs."""
    if mode not in MODES:
        raise ValueError('未知的证据来源')
    adapter_name, path, provider = MODES[mode]
    adapter = read_json(ADAPTERS / adapter_name)
    meta = read_json(REFERENCE / 'action_reference.json')
    sha = meta['source_video_sha256']
    source = next((s['id'] for s in binding.get('sources', []) if s.get('videoSha256') == sha), f'unbound:{sha[:12]}')
    candidate = adapter['evidenceLevel'] == 'candidate'
    observations = []
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for index, row in enumerate(csv.DictReader(handle)):
            label = int(row['label']) if row['label'].strip() else None
            mapped = adapter['labels'].get(str(label)) if label is not None else None
            trusted = not candidate and row['status'] in ('manual', 'rule')
            completed = row.get('completed', '').strip().lower()
            observations.append({
                'id': f'{mode}-{index}', 'source': source, 'start_s': float(row['start_s']), 'end_s': float(row['end_s']),
                'action': mapped['action'] if mapped else None, 'subject': mapped['subject'] if mapped else None,
                'target': row.get('target_id') or None, 'trusted': trusted,
                'idle': trusted and label in adapter['idleLabels'], 'status': row['status'],
                'confidence': float(row['confidence']) if row.get('confidence', '').strip() else None,
                'completed': {'true': True, 'false': False}.get(completed),
                'units': int(row['completed_units']) if row.get('completed_units', '').strip() else None,
                'provider': provider})
    observations.sort(key=lambda o: (o['end_s'], o['start_s']))
    window = meta['review_range']
    return {'run': {'source': source, 'start_s': window['start_s'], 'end_s': window['end_s'], 'kind': mode,
                    'cycleStartObserved': False,
                    'note': '仅工步6区间；之前的工步不在本轮窗口内，相应卡片应为无法观测而非缺失。'},
            'observations': observations, 'adapter': {'id': adapter['id'], 'evidenceLevel': adapter['evidenceLevel']}}
