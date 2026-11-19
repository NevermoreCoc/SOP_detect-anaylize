"""Board statistics over cycle records (already merged with reviews by cycles.with_reviews).

Compliance rate (user decision 2026-11-19): per cycle, ok / (ok + ng) of the
effective results — a review verdict overrides the kernel. Cycles still
awaiting review are counted on their own and left out of the denominator.
Per-step failures are a ranking, not the headline rate.
"""
import datetime
import statistics

BUCKETS = ('hour', 'day', 'shift')


def parse_time(value):
    """An ISO time; a bare date means its start. Naive values are local time."""
    if value is None or value == '':
        return None
    try:
        # Browsers send UTC as "...Z", which fromisoformat accepts only from Python 3.11.
        moment = datetime.datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    except ValueError:
        raise ValueError(f'时间格式不对：{value}')
    return moment if moment.tzinfo else moment.astimezone()


def select(records, start=None, end=None, results=None, check=None):
    """Records started in [start, end) with the given effective results and (optionally) a failed step."""
    start, end = parse_time(start), parse_time(end)
    out = []
    for r in records:
        t = parse_time(r['startedAt'])
        if (start and t < start) or (end and t >= end):
            continue
        if results and r['effective'] not in results:
            continue
        if check and not any(s['check'] == check and s['outcome'] == 'failed' for s in r['steps']):
            continue
        out.append(r)
    return out


def counts(records):
    ok = sum(r['effective'] == 'ok' for r in records)
    ng = sum(r['effective'] == 'ng' for r in records)
    return {'cycles': len(records), 'ok': ok, 'ng': ng,
            'pending': sum(r['effective'] == 'review' for r in records),
            'reviewed': sum(r.get('review') is not None for r in records),
            'compliance': round(ok / (ok + ng), 4) if ok + ng else None}


def quantile(sorted_values, q):
    if not sorted_values:
        return None
    pos = (len(sorted_values) - 1) * q
    low, high = int(pos), min(int(pos) + 1, len(sorted_values) - 1)
    return round(sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (pos - low), 3)


def spread(values):
    values = sorted(values)
    if not values:
        return {'n': 0, 'min': None, 'p10': None, 'median': None, 'p90': None, 'max': None, 'mean': None}
    return {'n': len(values), 'min': round(values[0], 3), 'p10': quantile(values, 0.1),
            'median': quantile(values, 0.5), 'p90': quantile(values, 0.9), 'max': round(values[-1], 3),
            'mean': round(statistics.fmean(values), 3)}


def bucket_key(record, bucket):
    t = parse_time(record['startedAt'])
    if bucket == 'hour':
        return t.strftime('%Y-%m-%d %H:00')
    if bucket == 'shift':
        return f"{t.strftime('%Y-%m-%d')} {record.get('shift') or '未分班'}"
    return t.strftime('%Y-%m-%d')


def step_key(step):
    return f"{step['check']}@{step['target']}" if step.get('target') else step['check']


def summarize(records, bucket='day'):
    if bucket not in BUCKETS:
        raise ValueError(f'bucket 必须是 {BUCKETS} 之一')
    trend = {}
    for r in records:
        trend.setdefault(bucket_key(r, bucket), []).append(r)
    steps, durations = {}, {}
    for r in records:
        for s in r['steps']:
            key = step_key(s)
            entry = steps.setdefault(key, {'key': key, 'check': s['check'], 'target': s.get('target'),
                                           'name': s['name'], 'cycles': 0, 'failed': 0, 'uncertain': 0,
                                           'standardS': s.get('standardS')})
            entry['cycles'] += 1
            entry['failed'] += s['outcome'] == 'failed'
            entry['uncertain'] += s['outcome'] == 'uncertain'
            if s.get('durationS') is not None:
                durations.setdefault(key, []).append(s['durationS'])
    ranking = sorted(steps.values(), key=lambda e: (-e['failed'], -e['uncertain'], e['key']))
    for e in ranking:
        e['failRate'] = round(e['failed'] / e['cycles'], 4) if e['cycles'] else None
    step_durations = []
    for e in steps.values():
        values = durations.get(e['key'], [])
        row = {k: e[k] for k in ('key', 'check', 'target', 'name', 'standardS')} | spread(values)
        row['overStandard'] = sum(v > e['standardS'] for v in values) if e['standardS'] else None
        step_durations.append(row)
    issue_types = {}
    for r in records:
        for i in r['issues']:
            issue_types[i['type']] = issue_types.get(i['type'], 0) + 1
    tally = lambda field: {k: sum(r.get(field) == k for r in records) for k in {r.get(field) for r in records}}
    return {
        'totals': counts(records),
        'cycleDuration': spread([r['durationS'] for r in records]),
        'trend': [{'bucket': k} | counts(v) for k, v in sorted(trend.items())],
        'stepRanking': ranking,
        'stepDurations': step_durations,
        'issueTypes': sorted(({'type': k, 'count': v} for k, v in issue_types.items()), key=lambda x: -x['count']),
        'cycleDurations': [{'id': r['id'], 'startedAt': r['startedAt'], 'durationS': r['durationS'],
                            'effective': r['effective']} for r in records],
        'endReasons': tally('endReason'), 'sourceCounts': tally('source'),
    }
