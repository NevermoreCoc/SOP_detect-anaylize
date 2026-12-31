"""把工具作业段对应到工艺检查项，产出判定内核能用的观察。

职责：工具动作只说明“哪个工具、在哪一摞、几秒到几秒”；这里结合工艺进度，定出它属于哪个检查项。
电动工具、涂漆各只对应一个检查项；同一把扳手先后用于紧接头、紧螺母、紧指示器，要分轮次判断：
间隔不长的扳手段算同一轮（工人自发多紧的一遍也在同一轮里）；这一轮开始时台面上已有装好的零件标志
（如油位指示器），就是紧那种零件；否则按“上一道完成后的第几轮”依次对应。对不上时不硬猜，交内核复核。
输入输出：入参是 tool_actions 的作业段、标志零件出现的时刻、连续看清画面的时段；
出参是平台线格式的观察列表（dict，可直接送 edge/records/view.py 与内核）。
边界：不判断是否合格、顺序对不对，那是内核的事；不出现检测器类别名与具体检查项名，映射都由配置给。
关键约束：观察只到“某一摞上做过”，不证明这一摞的每一个紧固点都做到了。
"""

ROUND_GAP_S = 60.0   # 同一工具的两段间隔超过这么久，算另一轮（开发默认值，未经验收）


def rounds(segments, gap_s):
    """把时间相近的作业段归成一轮：[[段…], …]；segments 须按开始时间排好。"""
    out = []
    for s in segments:
        if out and s['start_s'] - max(x['end_s'] for x in out[-1]) <= gap_s:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def assign_checks(segments, mapping, markers=None):
    """每个作业段属于哪个检查项，返回 [(段, 检查项 id 或 None, 说明)]，按开始时间排序。

    mapping: {工具: 检查项 id，或 {'after': 检查项 id, 'rounds': [检查项 id…],
              'whenSeen': {标志名: 检查项 id}, 'roundGapS': 秒}}。
      rounds 是 after 完成后依次的轮次；whenSeen 优先：该轮开始时标志已出现，就归到对应检查项。
    markers: {标志名: 最早稳定出现的时刻}。没有配置的工具不产出。
    """
    markers, out = markers or {}, []
    segments = sorted((s for s in segments if s['tool'] in mapping), key=lambda s: s['start_s'])
    ended = {}
    for s in segments:
        if isinstance(mapping[s['tool']], str):
            ended.setdefault(mapping[s['tool']], s['end_s'])
            out.append((s, mapping[s['tool']], ''))
    for tool, rule in mapping.items():
        if isinstance(rule, str):
            continue
        count = 0
        for group in rounds([s for s in segments if s['tool'] == tool], rule.get('roundGapS', ROUND_GAP_S)):
            start = group[0]['start_s']
            check = next((c for name, c in rule.get('whenSeen', {}).items() if markers.get(name, start + 1) <= start), None)
            reason = ''
            if check is None:
                if ended.get(rule['after'], start + 1) > start:
                    reason = '没看到前一道工序，分不清这一轮紧的是什么'
                elif count >= len(rule['rounds']):
                    reason = '紧固轮次多于工艺，分不清这一轮紧的是什么'
                else:
                    check = rule['rounds'][count]
                count += 1
            out += [(s, check, reason) for s in group]
    return sorted(out, key=lambda x: x[0]['start_s'])


def unsure_spans(unseen, assigned, targets, gap_s=ROUND_GAP_S):
    """“工具在手但没看清”的时段里，哪些可能补上了还缺证据的摞：[(起, 止, 检查项 id, 说明)]。

    unseen: ToolActions.unseen；归到时间上最近、相隔不超过 gap_s 的同工具作业段所属的检查项。
    该检查项在每一摞上都已有作业段时不必存疑，不产出；分不清是哪个检查项的也不产出。
    """
    done = {}
    for s, check, _ in assigned:
        done.setdefault(check, set()).add(targets.get(s['stack']))
    out = []
    for u in unseen:
        near = [(max(s['start_s'] - u['end_s'], u['start_s'] - s['end_s'], 0), i)
                for i, (s, _, _) in enumerate(assigned) if s['tool'] == u['tool']]
        distance, i = min(near, default=(gap_s + 1, None))
        check = assigned[i][1] if distance <= gap_s else None
        if check is not None and not set(targets.values()) <= done[check]:
            out.append((u['start_s'], u['end_s'], check, '工具在手但没看清，可能在紧固还缺证据的那一摞'))
    return out


def missing_spans(assigned, targets, span, unsure=(), gap_s=ROUND_GAP_S, min_s=2.0):
    """同一道工序别的摞做了、这一摞没看到时，可能漏看的时段：[(起, 止, 检查项 id, 目标, 说明)]。

    没看到不等于没做（工具可能没认出来），所以交内核转待复核，不直接当成漏做（2026-12-29 业务决定）。
    只找这道工序前后 gap_s 以内、又不越过相邻工序的空档；短于 min_s 的装不下一次作业，不算。
    找不到空档就不产出，仍由内核按漏做判。所有摞都没做的工序不在此列，也按漏做判。
    span: (起, 止)，止为 None 表示这一批还在进行：后面的工序已经开始才下结论，免得把还没轮到的摞报成漏看。
    unsure: unsure_spans 的结果，已经存疑的检查项不重复产出。
    """
    out, wanted, doubted = [], list(dict.fromkeys(targets.values())), {check for _, _, check, _ in unsure}
    busy = [(s['start_s'], s['end_s']) for s, _, _ in assigned] + [(a, b) for a, b, _, _ in unsure]
    for check in dict.fromkeys(c for _, c, _ in assigned if c is not None and c not in doubted):
        mine = [s for s, c, _ in assigned if c == check]
        done = {targets.get(s['stack']) for s in mine} - {None}
        first, last = min(s['start_s'] for s in mine), max(s['end_s'] for s in mine)
        others = [s for s, c, _ in assigned if c != check]
        following = min((s['start_s'] for s in others if s['start_s'] >= last), default=None)
        if not done or len(done) == len(wanted) or (span[1] is None and following is None):
            continue
        start = max([first - gap_s, span[0], *(s['end_s'] for s in others if s['end_s'] <= first)])
        end = min(t for t in (last + gap_s, span[1], following) if t is not None)
        out += [(a, b, check, target, '同一道工序别的摞做了，这一摞没看到作业，可能是没认出工具')
                for a, b in (subtract((start, end), busy) if end > start else []) if b - a >= min_s
                for target in wanted if target not in done]
    return out


def marker_times(sightings, hold_s=3.0):
    """标志零件最早稳定出现的时刻：连续看到（中断不超过 1 秒）满 hold_s 才算，返回起点；没有则 None。"""
    first = last = None
    for t in sightings:
        if last is None or t - last > 1.0:
            first = t
        last = t
        if t - first >= hold_s:
            return first
    return None


def subtract(span, holes):
    """时段 (a, b) 扣掉若干时段后剩下的部分。"""
    out, cursor = [], span[0]
    for a, b in sorted(holes):
        if b <= cursor or a >= span[1]:
            continue
        if a > cursor:
            out.append((cursor, a))
        cursor = max(cursor, b)
    return out + ([(cursor, span[1])] if cursor < span[1] else [])


def observations(assigned, checks, targets, source, watched, unsure=(), trusted=(), missing=()):
    """生成平台线格式的观察，按开始时间排序。

    assigned: assign_checks 的结果；checks: {检查项 id: 工艺里的检查项}，取动作与对象；
    targets: {摞 id: 工位绑定里的物理目标}；watched: [(起, 止)] 画面连续、油箱在跟踪的时段；
    unsure: [(起, 止, 检查项 id, 说明)] 可能在做但看不清的时段；
    trusted: 可以当完成证据的检查项（对应工位配置的 developmentTrust），其余只作候选；
    missing: missing_spans 的结果，某一摞可能漏看的时段。
    没有作业、画面又看得清的时段产出背景观察（idle），让内核知道“这段看过、没有做”。
    """
    out, busy = [], []

    def add(**fields):
        """补上编号与共用字段。"""
        out.append({'id': f'w{len(out) + 1}', 'source': source, 'provider': 'tool-actions', 'subject': None,
                    'target': None, 'completed': None, 'check': None, **fields})

    for s, check, reason in assigned:
        span = {'start_s': s['start_s'], 'end_s': s['end_s'], 'target': targets.get(s['stack'])}
        busy.append((s['start_s'], s['end_s']))
        if check is None or span['target'] is None:
            add(**span, action=None, trusted=False, status=reason or '作业的油箱摞不在工位绑定内')
        else:
            add(**span, action=checks[check]['atom'], subject=checks[check]['subject'], check=check, completed=True,
                trusted=check in trusted, status='development_rule' if check in trusted else 'candidate')
    for a, b, check, reason in unsure:
        for x, y in subtract((a, b), busy):
            add(start_s=x, end_s=y, action=checks[check]['atom'], subject=checks[check]['subject'], check=check,
                trusted=False, status=reason)
        busy.append((a, b))
    for a, b, check, target, reason in missing:
        add(start_s=a, end_s=b, target=target, action=checks[check]['atom'], subject=checks[check]['subject'], check=check,
            trusted=False, status=reason)
    busy += [(a, b) for a, b, *_ in missing]
    for span in watched:
        for a, b in subtract(span, busy):
            add(start_s=a, end_s=b, action=None, idle=True, trusted=True, status='observed')
    return sorted(out, key=lambda o: (o['start_s'], o['end_s']))


def scoped_recipe(recipe, recognised):
    """只保留能识别的检查项，得到可以判定的工艺，返回 (工艺, 被去掉的检查项 id 列表)。

    去掉的检查项若是别人的前置，就改接到它自己的前置上，顺序要求不丢。用来在部分工序还没有识别能力时，
    先判能判的部分，而不是把没识别的工序当成漏做。对应位置的前置改接后仍按对应位置核对。
    去掉的检查项名称记在返回工艺的 unrecognised 里：只要有，内核就不会把整批判成合格。
    """
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}

    def parents(cid):
        """某检查项的前置，把去掉的逐级换成它们自己的前置：{(检查项, scope)}，保持顺序去重。"""
        found = {}
        for d in checks[cid].get('requires', []):
            for p in d['from']:
                if p in recognised:
                    found[(p, d['scope'])] = None
                else:
                    found.update(dict.fromkeys(parents(p)))
        return list(found)

    cards = []
    for card in recipe['cards']:
        kept = [{**c, 'requires': [{'from': [p], 'scope': scope} for p, scope in parents(c['id'])]}
                for c in card['checks'] if c['id'] in recognised]
        if kept:
            cards.append({**card, 'checks': kept})
    skipped = [c for c in checks if c not in recognised]
    names = [*recipe.get('unrecognised', []), *(checks[c].get('title', c) for c in skipped)]
    return {**recipe, 'cards': cards, 'unrecognised': names}, skipped
