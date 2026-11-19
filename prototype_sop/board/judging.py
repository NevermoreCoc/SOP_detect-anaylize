"""Kernel judgment of one cycle window, in the structure cycle records are built from.

Same fields the replay page's judgment has (run_pipeline.rejudge): nodes with
their final state and attributed observations, the observations, the state
timeline and the issues. Everything comes from sop_run_view / sop_kernel.
"""
from sop_run_view import build_run, final_summary, judge, node_observations, node_states, timeline


def wire(o):
    """An observation with the optional wire fields spelled out, as evidence_adapter defaults them."""
    return {'trusted': True, 'idle': False, 'target': None, 'targetOptions': [], **o}


def cycle_view(recipe, binding, atoms, observations, source, start_s, end_s, cycle_start_observed=True):
    spec = {'start_s': start_s, 'end_s': end_s, 'cycleStartObserved': cycle_start_observed}
    return build_run(spec, recipe, binding, atoms, [wire(o) for o in observations], source)


def closed_judgment(view):
    summary = final_summary(view)
    return {
        'status': summary['status'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'final': f,
                   'observations': [o['id'] for o in node_observations(n, view)]}
                  for n, f in zip(view['nodes'], summary['nodes'])],
        'observations': [{k: o.get(k) for k in ('id', 'check', 'start_s', 'end_s', 'target', 'trusted', 'status')}
                         for o in view['observations']],
        'timeline': timeline(view), 'issues': summary['issues']}


def open_state(view, t):
    """Where a running cycle stands at time t: per-node display state, kernel status and next steps."""
    evaluation = judge(view, t, closed=False)
    states = node_states(view, evaluation, t)
    return {
        't': t, 'status': evaluation['status'], 'complete': bool(evaluation['all_required_completed']),
        'completionS': evaluation['completion_time_s'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                   'kernelStatus': evaluation['step_status'][n['check']]['status']}
                  for n, s in zip(view['nodes'], states)],
        'next': [{'check': x['label'], 'targets': x['targets']} for x in evaluation.get('next_steps', [])],
        'issues': [{k: i.get(k) for k in ('type', 'label', 'target_id', 'message')} for i in evaluation['issues']]}
