"""Compare two runs of the same recording: what a config change does to recognition and judgment.

After EricPomerantz/SOP `evaluation/compare.py` (commit 3f004fd), which
compares two evaluation reports, and the behaviour-level parity check of
VisionInspectionSystem's edge port (per-condition true/false agreement, not
coordinates). Needs no ground truth: it says what changed, not which side is right.

Each side is {'run': run.json, 'judgment': run_pipeline.recognition_judgment(),
'observations': [...], 'frames': frame_states.json or None}. Manual
confirmations are left out on purpose, so only the configs differ.
"""

TIME_TOLERANCE_S = 0.5      # completion times closer than this count as unchanged
MATCH_IOU = 0.3             # observation intervals at least this similar are the same occurrence
STATE_RANK = {'done': 3, 'review': 2, 'candidate': 1, 'manual': 1}


def overlap(a, b):
    """Time window both runs cover, or None."""
    start, end = max(a['start_s'], b['start_s']), min(a['end_s'], b['end_s'])
    return (start, end) if end > start else None


def iou(a, b):
    inter = max(0.0, min(a['end_s'], b['end_s']) - max(a['start_s'], b['start_s']))
    union = max(a['end_s'], b['end_s']) - min(a['start_s'], b['start_s'])
    return inter / union if union > 0 else 0.0


def config_label(run):
    if run.get('shadow'):
        return run['shadow']['label']
    return f"工艺 v{run['recipe']['version']} · 工位绑定 v{run['binding']['version']}"


def direction(a, b):
    """'more' when b is further towards done than a, 'less' when behind, 'other' when just different."""
    ra, rb = STATE_RANK.get(a, 0), STATE_RANK.get(b, 0)
    return 'more' if rb > ra else 'less' if rb < ra else 'other'


def compare_nodes(a, b, tolerance=TIME_TOLERANCE_S):
    rows = []
    nodes_a = {(n['check'], n['target']): n for n in a['nodes']}
    nodes_b = {(n['check'], n['target']): n for n in b['nodes']}
    for key in list(nodes_a) + [k for k in nodes_b if k not in nodes_a]:
        na, nb = nodes_a.get(key), nodes_b.get(key)
        row = {'check': key[0], 'target': key[1], 'name': (na or nb)['name'],
               'a': na and {k: na[k] for k in ('state', 'kernelStatus', 'completedAt')},
               'b': nb and {k: nb[k] for k in ('state', 'kernelStatus', 'completedAt')}}
        if na is None or nb is None:
            row['change'] = 'added' if na is None else 'removed'
        elif na['state'] != nb['state']:
            row['change'], row['direction'] = 'state', direction(na['state'], nb['state'])
        elif (na['completedAt'] is None) != (nb['completedAt'] is None) or (
                na['completedAt'] is not None and abs(na['completedAt'] - nb['completedAt']) > tolerance):
            row['change'] = 'time'
        else:
            row['change'] = None
        if na and nb and na['completedAt'] is not None and nb['completedAt'] is not None:
            row['shift_s'] = round(nb['completedAt'] - na['completedAt'], 2)
        rows.append(row)
    return rows


def compare_observations(a, b, window, min_iou=MATCH_IOU):
    """Per check: which observation intervals both runs found, and which only one of them did."""
    def inside(o):
        return window is None or (o['end_s'] > window[0] and o['start_s'] < window[1])
    out = []
    checks = list(dict.fromkeys([o['check'] for o in a] + [o['check'] for o in b]))
    for check in checks:
        left = [o for o in a if o['check'] == check and inside(o)]
        right = [o for o in b if o['check'] == check and inside(o)]
        pairs = sorted(((iou(x, y), i, j) for i, x in enumerate(left) for j, y in enumerate(right)
                        if x.get('target') == y.get('target') and iou(x, y) >= min_iou), reverse=True)
        used_a, used_b, matched = set(), set(), []
        for score, i, j in pairs:
            if i in used_a or j in used_b:
                continue
            used_a.add(i)
            used_b.add(j)
            matched.append({'a': left[i]['id'], 'b': right[j]['id'], 'iou': round(score, 3),
                            'startShift_s': round(right[j]['start_s'] - left[i]['start_s'], 2),
                            'endShift_s': round(right[j]['end_s'] - left[i]['end_s'], 2)})
        span = lambda o: {k: o.get(k) for k in ('id', 'start_s', 'end_s', 'target')}  # noqa: E731
        out.append({'check': check, 'countA': len(left), 'countB': len(right), 'matched': matched,
                    'onlyA': [span(o) for i, o in enumerate(left) if i not in used_a],
                    'onlyB': [span(o) for i, o in enumerate(right) if i not in used_b]})
    return out


def compare_frames(a, b, window):
    """Per check, frame by frame on the times both runs sampled: how often the condition states agree.

    agreement: same state over all common frames; knownAgreement: same over frames
    both runs could judge (the behaviour-level parity); flips count each kind of change.
    """
    if not a or not b:
        return None
    index_b = {round(t, 3): i for i, t in enumerate(b['times'])}
    common = [(i, index_b[round(t, 3)]) for i, t in enumerate(a['times'])
              if round(t, 3) in index_b and (window is None or window[0] <= t < window[1])]
    rows = []
    for check in list(dict.fromkeys(list(a['states']) + list(b['states']))):
        sa, sb = a['states'].get(check), b['states'].get(check)
        if sa is None or sb is None:
            rows.append({'check': check, 'frames': 0, 'onlyIn': 'b' if sa is None else 'a'})
            continue
        flips = {}
        same = known = known_same = 0
        for i, j in common:
            x, y = sa[i], sb[j]
            same += x == y
            if x != '?' and y != '?':
                known += 1
                known_same += x == y
            if x != y:
                flips[f'{x}{y}'] = flips.get(f'{x}{y}', 0) + 1
        rows.append({'check': check, 'frames': len(common),
                     'agreement': round(same / len(common), 4) if common else None,
                     'knownAgreement': round(known_same / known, 4) if known else None,
                     'trueToFalse': flips.get('10', 0), 'falseToTrue': flips.get('01', 0),
                     'becameUnknown': flips.get('1?', 0) + flips.get('0?', 0),
                     'becameKnown': flips.get('?1', 0) + flips.get('?0', 0)})
    return rows


def compare_issues(a, b):
    key = lambda i: (i['type'], i.get('label'))  # noqa: E731
    keys_a, keys_b = {key(i) for i in a}, {key(i) for i in b}
    return {'added': [i for i in b if key(i) not in keys_a], 'removed': [i for i in a if key(i) not in keys_b]}


def compare(a, b, tolerance=TIME_TOLERANCE_S):
    """Everything that differs between run a (baseline) and run b (candidate)."""
    ra, rb = a['run'], b['run']
    if ra['video']['sha256'] != rb['video']['sha256']:
        raise ValueError('两次运行用的不是同一段录像，不能对比')
    if ra['recipe']['id'] != rb['recipe']['id']:
        raise ValueError('两次运行不是同一个工艺，不能对比')
    window = overlap(ra['window'], rb['window'])
    if window is None:
        raise ValueError('两次运行的时间段没有重叠')
    nodes = compare_nodes(a['judgment'], b['judgment'], tolerance)
    observations = compare_observations(a['observations'], b['observations'], window)
    frames = compare_frames(a.get('frames'), b.get('frames'), window)
    issues = compare_issues(a['judgment']['issues'], b['judgment']['issues'])
    known = [f for f in frames or [] if f.get('knownAgreement') is not None]
    lowest = min(known, key=lambda f: f['knownAgreement'], default=None)
    summary = {
        'verdictChanged': a['judgment']['status'] != b['judgment']['status'],
        'nodesChanged': sum(1 for n in nodes if n['change']),
        'moreDone': sum(1 for n in nodes if n.get('direction') == 'more'),
        'lessDone': sum(1 for n in nodes if n.get('direction') == 'less'),
        'observationsOnlyA': sum(len(o['onlyA']) for o in observations),
        'observationsOnlyB': sum(len(o['onlyB']) for o in observations),
        'issuesAdded': len(issues['added']), 'issuesRemoved': len(issues['removed']),
        'lowestAgreement': lowest and {'check': lowest['check'], 'knownAgreement': lowest['knownAgreement']},
        'framesCompared': bool(frames)}
    summary['identical'] = not (summary['verdictChanged'] or summary['nodesChanged'] or summary['observationsOnlyA']
                                or summary['observationsOnlyB'] or summary['issuesAdded'] or summary['issuesRemoved']
                                or any(f.get('trueToFalse') or f.get('falseToTrue') or f.get('becameUnknown')
                                       or f.get('becameKnown') or f.get('onlyIn') for f in frames or []))
    side = lambda r, j: {'run': r['id'], 'label': config_label(r), 'status': j['status'],  # noqa: E731
                         'window': r['window'], 'shadow': bool(r.get('shadow'))}
    return {'a': side(ra, a['judgment']), 'b': side(rb, b['judgment']),
            'window': {'start_s': window[0], 'end_s': window[1]},
            'windowsDiffer': ra['window'] != rb['window'],
            'video': {'sha256': ra['video']['sha256'], 'purpose': ra['video'].get('purpose')},
            'summary': summary, 'nodes': nodes, 'observations': observations, 'frames': frames, 'issues': issues}
