"""How a judged run looks over time: nodes, their states from the kernel, banner text and key observations.

Shared by the offline demo renderer and the platform's replay page, so both
show the same thing. Nodes come from the recipe's checks; every state is
derived from a sop_kernel evaluation of the observations finished by that
time. Nothing here decides completion.
"""
from app.analysis.evidence_adapter import observation_from_dict
from app.recognition.recognition_engine import condition_objects, recognition_errors
from app.kernel import compile_recipe, evaluate, recipe_errors

EPS = 1e-6


def node_info(recipe, binding):
    """Display facts of every check, all derived from the recipe and binding."""
    info = {}
    for card in recipe['cards']:
        number = card['title'].split(' · ')[0]
        for c in card['checks']:
            r = c.get('recognition') or {}
            objects = list(dict.fromkeys(o for cond in r.get('frame', []) for o in condition_objects(cond)))
            title = c.get('title', c['id'])
            info[c['id']] = {'check': c['id'], 'name': f'{number} {title}', 'banner': f'工步{number} · {title}',
                             'objects': objects,
                             'showPen': any(binding.get('objects', {}).get(o, {}).get('keypoints') for o in objects),
                             'showCount': bool(r.get('countUnits')), 'showTarget': r.get('target') == 'contact'}
    return info


def build_run(spec, recipe, binding, atoms, observations, source=None):
    """Plan, nodes, observations and their attribution to recipe checks, all decided by the kernel."""
    errors = recipe_errors(recipe, binding, atoms) + recognition_errors(recipe, binding)[0]
    if errors:
        raise ValueError('；'.join(errors))
    plan = compile_recipe(recipe, binding, atoms)
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
    info = node_info(recipe, binding)
    unknown = [n['check'] for n in spec.get('nodes', []) if n['check'] not in checks]
    if unknown:
        raise ValueError(f'演示节点引用了工艺中不存在的检查项：{unknown}')
    target_names = binding.get('targetNames', {})
    nodes = []
    for n in spec.get('nodes') or [{'check': k} for k in checks]:
        node = {**info[n['check']], **n}
        if n.get('target') and 'name' not in n:
            node['name'] += target_names.get(n['target'], n['target'])
        nodes.append(node)
    observations = sorted((o for o in observations if spec['start_s'] <= o['start_s'] < spec['end_s']),
                          key=lambda o: (o['start_s'], o['end_s']))
    run = {'plan': plan, 'checks': checks, 'nodes': nodes, 'source': source or binding['sources'][0]['id'],
           'observations': observations, 'targetNames': target_names, 'objectNames': recipe.get('objects', {}),
           'identity': binding.get('identity', {}), 'start_s': spec['start_s'], 'end_s': spec['end_s'],
           'cycleStartObserved': spec.get('cycleStartObserved', True),
           'recognizable': {k for k, c in checks.items() if c.get('recognition')}}
    full = judge(run, spec['end_s'], closed=True)
    run['step'] = {e['id']: e['step'] for e in full['log'] if e.get('step')}
    run['ends'] = sorted(o['end_s'] for o in observations)
    return run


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


def node_states(run, evaluation, t, include_active=True):
    """Display state of each node at time t, from the kernel's evaluation.

    include_active=False leaves out "in progress", for snapshots a player
    combines with the observation intervals itself.
    """
    states = []
    for node in run['nodes']:
        key, check = node['check'], run['checks'][node['check']]
        mine = node_observations(node, run)
        finished = [o for o in mine if o['end_s'] <= t + EPS]
        status = evaluation['step_status'][key]['status']
        if node.get('target'):
            req = next(r for r in evaluation['requirements'] if r['label'] == key)
            done = node['target'] in req['observed_targets']
        else:
            done = status == 'complete'
        if include_active and any(o['start_s'] <= t < o['end_s'] for o in mine):
            states.append('active')
        elif done:
            states.append('done')
        elif status in ('review', 'partial') and any(o['trusted'] for o in finished):
            # Trusted (e.g. manually confirmed) evidence the kernel still cannot accept: show why.
            states.append('review')
        elif 'manual' in check.get('evidenceSources', ()):
            states.append('manual')
        elif finished:
            states.append('candidate')
        elif key not in run['recognizable']:
            states.append('unsupported')
        else:
            states.append('idle')
    return states


def node_for(run, o):
    """The node an observation is shown under (exact target first, else the check's first node)."""
    step = run['step'].get(o['id'])
    nodes = [n for n in run['nodes'] if n['check'] == step]
    return next((n for n in nodes if n.get('target') == obs_target(o)), nodes[0] if nodes else None)


def current(run, t):
    """The in-progress attributed observation to show in the banner: trusted first, then earliest."""
    now = [o for o in run['observations'] if o['start_s'] <= t < o['end_s'] and o['id'] in run['step']]
    if not now:
        return None
    o = min(now, key=lambda o: (not o['trusted'], o['start_s']))
    node = node_for(run, o)
    return (o, node) if node else None


def banner_text(node, o, target_names):
    name = node['banner']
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


def node_boxes(node, frame):
    """(object, box) the node's recognition looked at in this frame."""
    if frame is None:
        return []
    return [(obj, b) for obj in node['objects'] for b in frame.boxes(obj)]


def timeline(run):
    """Node states (without "in progress") and kernel reasons after each observation finishes.

    A player shows the last snapshot at or before the playback time and marks
    a node in progress from the observation intervals.
    """
    times = sorted({run['start_s']} | {o['end_s'] for o in run['observations'] if o['end_s'] <= run['end_s'] + EPS})
    snapshots = []
    for t in times:
        evaluation = judge(run, t)
        snapshots.append({'t': t, 'states': node_states(run, evaluation, t, include_active=False),
                          'reasons': [evaluation['step_status'][n['check']]['reasons'] for n in run['nodes']],
                          'next': [{'check': n['label'], 'targets': n['targets']} for n in evaluation.get('next_steps', [])]})
    return snapshots


def final_summary(run):
    """The closed-window kernel judgment of the whole run, per node."""
    final = judge(run, run['end_s'], closed=True)
    return {'status': final['status'], 'snapshot': final['plan'],
            'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                       'kernelStatus': final['step_status'][n['check']]}
                      for n, s in zip(run['nodes'], node_states(run, final, run['end_s']))],
            'issues': final['issues'], 'rework': final['rework'], 'uncertain': final['uncertain_intervals'],
            'log': [{k: v for k, v in e.items()} for e in final['log']]}


def crop_box(found, size, aspect, margin=40):
    """Region around the boxes, padded to the thumbnail aspect; None when none detected."""
    w, h = size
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


def banner_segments(run):
    """[start, end) spans with the observation the banner shows (see current()), adjacent spans merged."""
    edges = sorted({run['start_s'], run['end_s']} | {o['start_s'] for o in run['observations']}
                   | {o['end_s'] for o in run['observations']})
    edges = [t for t in edges if run['start_s'] - EPS <= t <= run['end_s'] + EPS]
    segments = []
    for a, b in zip(edges, edges[1:]):
        shown = current(run, (a + b) / 2)
        if shown is None:
            continue
        o, node = shown
        if segments and segments[-1]['observation'] == o['id'] and abs(segments[-1]['end_s'] - a) <= EPS:
            segments[-1]['end_s'] = b
            continue
        segments.append({'start_s': a, 'end_s': b, 'observation': o['id'], 'node': run['nodes'].index(node),
                         'text': banner_text(node, o, run['targetNames']),
                         'evidence': o['status'] if o['status'] in ('development', 'manual', 'accepted') or o['trusted']
                         else 'candidate'})
    return segments
