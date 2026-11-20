"""Kernel judgment of one cycle window, in the structure cycle records are built from.

Same fields the replay page's judgment has (run_pipeline.rejudge): nodes with
their final state and attributed observations, the observations, the state
timeline and the issues — plus, per node, the plain-language facts of
board.explain and the expected/observed step order. Everything comes from
sop_run_view / sop_kernel.
"""
import functools

import sop_configs
from prototype_sop.board.explain import Names, describe
from sop_run_view import build_run, final_summary, judge, node_observations, node_states, timeline


@functools.lru_cache(maxsize=1)
def default_subjects():
    return sop_configs.load_library().get('subjects', {})


def wire(o):
    """An observation with the optional wire fields spelled out, as evidence_adapter defaults them."""
    return {'trusted': True, 'idle': False, 'target': None, 'targetOptions': [], **o}


def cycle_view(recipe, binding, atoms, observations, source, start_s, end_s, cycle_start_observed=True,
               subjects=None):
    spec = {'start_s': start_s, 'end_s': end_s, 'cycleStartObserved': cycle_start_observed}
    view = build_run(spec, recipe, binding, atoms, [wire(o) for o in observations], source)
    view['names'] = Names(recipe, binding, atoms, subjects if subjects is not None else default_subjects())
    return view


def explained(view, evaluation, states, closed):
    return [describe(n, view['checks'][n['check']], evaluation, view['names'], s, closed)
            for n, s in zip(view['nodes'], states)]


def order(evaluation):
    return {'expected': list(evaluation['expected_order']), 'observed': list(evaluation['observed_order'])}


def closed_judgment(view):
    summary = final_summary(view)
    evaluation = judge(view, view['end_s'], closed=True)
    facts = explained(view, evaluation, [n['state'] for n in summary['nodes']], True)
    return {
        'status': summary['status'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'final': f, 'explain': x,
                   'observations': [o['id'] for o in node_observations(n, view)]}
                  for n, f, x in zip(view['nodes'], summary['nodes'], facts)],
        'observations': [{k: o.get(k) for k in ('id', 'check', 'start_s', 'end_s', 'target', 'trusted', 'status')}
                         for o in view['observations']],
        'timeline': timeline(view), 'issues': summary['issues'], 'order': order(evaluation)}


def open_state(view, t):
    """Where a running cycle stands at time t: per-node display state, kernel status and next steps."""
    evaluation = judge(view, t, closed=False)
    states = node_states(view, evaluation, t)
    facts = explained(view, evaluation, states, False)
    return {
        't': t, 'status': evaluation['status'], 'complete': bool(evaluation['all_required_completed']),
        'completionS': evaluation['completion_time_s'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                   'kernelStatus': evaluation['step_status'][n['check']]['status'],
                   'objects': n.get('objects', []), **x}
                  for n, s, x in zip(view['nodes'], states, facts)],
        'next': [{'check': x['label'], 'targets': x['targets']} for x in evaluation.get('next_steps', [])],
        'issues': [{k: i.get(k) for k in ('type', 'label', 'target_id', 'message')} for i in evaluation['issues']],
        'order': order(evaluation)}
