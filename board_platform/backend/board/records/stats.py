"""看板统计：只对 Orin 上报的轮记录做汇总，不参与判定。

合规率（按轮）：ok / (ok + ng)。内核判为待复核（review）的轮单列，不进分母。
各步失败率做成排行，不是主指标。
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
    t = parse_time(record['startedAt']).astimezone()     # Orin 的系统时区可能与看板不同，统一按看板本地时间归段
    if bucket == 'hour':
        return t.strftime('%Y-%m-%d %H:00')
    if bucket == 'shift':
        return f"{t.strftime('%Y-%m-%d')} {record.get('shift') or '未分班'}"
    return t.strftime('%Y-%m-%d')


def step_key(step):
    return f"{step['check']}@{step['target']}" if step.get('target') else step['check']


def fill(trend, bucket, start=None, end=None, now=None, limit=800):
    """趋势补上没有轮的时段（轮数为 0、合规率为空），图上才看得出断档。

    按天从 start 补到 end／现在；按小时只补首末两轮之间，免得把没开工的时段也画出来。
    班次没有连续刻度，原样返回；超过 limit 段时每处断档只补一段，折线仍会断开。
    """
    if bucket == 'shift' or not trend:
        return trend
    pattern, step = (('%Y-%m-%d %H:00', datetime.timedelta(hours=1)) if bucket == 'hour'
                     else ('%Y-%m-%d', datetime.timedelta(days=1)))
    read = lambda text: datetime.datetime.strptime(text, pattern)
    first, last = read(trend[0]['bucket']), read(trend[-1]['bucket'])
    if bucket == 'day':
        now = now or datetime.datetime.now().astimezone()
        begin, stop = parse_time(start), parse_time(end)
        if begin:
            first = min(first, read(begin.astimezone().strftime(pattern)))
        final = min(now, stop - datetime.timedelta(microseconds=1)) if stop else now
        last = max(last, read(final.astimezone().strftime(pattern)))
    if (last - first) / step >= limit:
        out = []
        for row in trend:
            if out and read(row['bucket']) - read(out[-1]['bucket']) > step:
                out.append({'bucket': (read(out[-1]['bucket']) + step).strftime(pattern)} | counts([]))
            out.append(row)
        return out
    known, out = {t['bucket']: t for t in trend}, []
    while first <= last:
        key = first.strftime(pattern)
        out.append(known.get(key) or {'bucket': key} | counts([]))
        first += step
    return out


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
