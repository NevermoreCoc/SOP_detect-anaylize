"""Synthetic demo cycles (source=synthetic) for filling the board while real cycles are scarce.

Not model output and not measured durations: each cycle reuses the platform's
synthetic event stream (platform_api.simulate, one case per cycle), stretches
it with seeded random step durations and is judged by the kernel like any
other cycle. Records carry source=synthetic and `synthetic.case`; statistics
exclude them unless asked, and the page always marks them.
"""
import datetime
import random

from prototype_sop import platform_api
from prototype_sop.board import cycles
from prototype_sop.board.judging import closed_judgment, cycle_view

CASES = {'normal': 0.7, 'missing': 0.1, 'early': 0.07, 'repeat': 0.05, 'rework': 0.05, 'unknown': 0.03}


def stretched(observations, rng, base, gap=(1.0, 6.0)):
    """Actions in their simulated order with random durations; idle evidence refilled around them."""
    actions = sorted((o for o in observations if not o.get('idle')), key=lambda o: (o['start_s'], o['end_s']))
    out, t = [], rng.uniform(*gap)
    for o in actions:
        check = o.get('fixtureCheckId')
        duration = max(0.5, rng.lognormvariate(0, 0.25) * base.get(check, 5.0))
        out.append({**o, 'start_s': round(t, 2), 'end_s': round(t + duration, 2)})
        t += duration + rng.uniform(*gap)
    source = observations[0]['source']
    cursor, filled = 0.0, []
    for n, o in enumerate(out):
        if o['start_s'] > cursor:
            filled.append({'id': f'idle-{n}', 'source': source, 'start_s': cursor, 'end_s': o['start_s'],
                           'action': None, 'idle': True, 'provider': '演示输入', 'status': 'manual'})
        cursor = max(cursor, o['end_s'])
    end = round(cursor + rng.uniform(*gap), 2)
    filled.append({'id': 'idle-end', 'source': source, 'start_s': cursor, 'end_s': end, 'action': None,
                   'idle': True, 'provider': '演示输入', 'status': 'manual'})
    return sorted(out + filled, key=lambda o: (o['end_s'], o['start_s'])), end


def generate(store, station, recipe, binding, atoms, count, seed=0, start=None, spacing_s=(20, 240), shift_of=None):
    """Append `count` synthetic cycles for a station, back to back from `start` (default: now − total)."""
    if not 1 <= count <= 2000:
        raise ValueError('合成轮数须在 1～2000 之间')
    rng = random.Random(seed)
    checks = [c['id'] for card in recipe['cards'] for c in card['checks']]
    base = {c: rng.uniform(4, 25) for c in checks}
    plans = []
    for _ in range(count):
        case = rng.choices(list(CASES), weights=list(CASES.values()))[0]
        observations, end = stretched(platform_api.simulate(recipe, binding, case)['observations'], rng, base)
        plans.append((case, observations, end, rng.uniform(*spacing_s)))
    total = sum(end + pause for _, _, end, pause in plans)
    clock = start or (datetime.datetime.now().astimezone() - datetime.timedelta(seconds=total))
    written = []
    for case, observations, end, pause in plans:
        source = observations[0]['source']
        view = cycle_view(recipe, binding, atoms, observations, source, 0.0, end)
        judgment = closed_judgment(view)
        started_at = clock.isoformat(timespec='seconds')
        record = cycles.build_record(
            judgment, station=station['id'], source='synthetic', recipe=recipe, binding=binding,
            started_at=started_at, window={'start_s': 0.0, 'end_s': end},
            end_reason='complete' if judgment['status'] == 'PASS' else 'idle_timeout',
            cycle_id=store.new_id(station['id'], started_at),
            shift=shift_of(clock.strftime('%H:%M')) if shift_of else None,
            extra={'synthetic': {'case': case, 'seed': seed}})
        written.append(store.append(record))
        clock += datetime.timedelta(seconds=end + pause)
    return written
