"""一轮判定主流程 evaluate。"""
from __future__ import annotations

import math
from dataclasses import replace

from edge.judging.evidence import (
    _assign, _completes, _source_ok, match_steps, merge_repeats, next_steps, requirement_time,
)
from edge.judging.interval import _build_occurrences, _clip, _subtract, _union
from edge.judging.models import EPS, MEASUREMENT_SOURCES
from edge.judging.validate import validate_plan


def evaluate(plan, observations, source, start_s, end_s, closed=True, cycle_start_observed=True):
    """用一份计划快照评估一轮（一个来源的一个时间窗）并给出判定结果。

    plan: 计划快照；observations: 该来源给出的观察（其他来源的进日志但不参与判定）。
    source: 本轮绑定的工位／录像 id；start_s / end_s: 本轮起止秒数。
    closed: False 表示这一轮还没结束（结果 status 为 RUNNING）。
    cycle_start_observed: False 表示时间窗从轮中途开始——前置可能在此之前就发生过，
        因此缺前置不能判顺序异常，只能转待复核。
    异常：计划不自洽或起止时间非法时抛 ValueError。

    判定步骤（顺序即算法结构）：
    1. 逐条观察过滤：来源不符、落在时间窗外的进 log 并标记 rejected／outside；其余按窗口裁剪。
    2. 观测覆盖：把可信证据求并集，再从整轮里扣掉，剩下的未观测段按连续段分组；只有配置了容忍上限、
       段足够短、且其中没有隐藏的候选时才算 tolerated_gaps，否则进 uncertain_intervals 并记为阻断性间隙。
    3. 目标补全：位置缺失但候选唯一、或绑定只解析出一个目标时，补出目标再参与合并。
    4. 合并成发生（_build_occurrences）并归属步骤（_assign）；冲突与未归属的转复核。
    5. 按开始时间顺序核对前置：只看在本次开始前结束的有效发生；缺证据时区分「看不清」与
       「可能发生在未观测时段」，后者转 uncertain_prerequisite，只有确实没做才判 wrong_order。
    6. 已判非有效的发生，若之后在同一目标有有效重做，改记 rework（返工），不算失败。
    7. 汇总每步的完成／出现情况，补 missing_step、repeated_step、测量不符、必做项未完成等问题，
       并把每条观察标成 accepted／extra／duplicate／candidate／observed 等处理结果。
    返回：dict，主要键为 status（PASS／FAIL／INDETERMINATE／RUNNING）、requirements（每步完成情况）、
    issues、rework、uncertain_intervals、tolerated_gaps、next_steps、step_status、timeline、log、
    missing_steps、observed_order、expected_order、all_required_completed、completion_time_s、plan（版本快照）。
    """
    errors = validate_plan(plan)
    if errors:
        raise ValueError('；'.join(errors))
    if not math.isfinite(start_s) or not math.isfinite(end_s) or end_s <= start_s:
        raise ValueError('需要有效的一轮起止时间（秒）。')
    log, selected, clipped_ids = [], [], set()
    for o in observations:
        entry = {'id': o.id, 'start_s': o.start_s, 'end_s': o.end_s, 'action': o.action, 'subject': o.subject,
                 'target': o.target, 'provider': o.provider, 'status': o.status, 'confidence': o.confidence}
        log.append(entry)
        if o.source != source:
            entry.update(decision='rejected', message='证据来源不属于本轮绑定的工位／录像')
            continue
        if not (o.start_s < end_s - EPS and o.end_s > start_s + EPS):
            entry.update(decision='outside', message='不在本轮时间范围内')
            continue
        clipped, was_clipped = _clip(o, start_s, end_s)
        if was_clipped:
            clipped_ids.add(id(clipped))
        selected.append(clipped)
        entry['_obs'] = clipped
    steps = {s.key: s for s in plan.steps}
    uncertain, issues, tolerated, rework = [], [], [], []
    step_review = {s.key: [] for s in plan.steps}

    def review(step, reason, occ=None, blocking=True):
        """登记一条复核原因；blocking 为真时同时计入阻断性的待复核区间（没有发生对象时用整轮时间窗）。"""
        step_review[step.key].append(reason)
        if blocking:
            uncertain.append({'start_s': occ.start_s if occ else start_s, 'end_s': occ.end_s if occ else end_s,
                              'reason': reason, 'step': step.key})

    # 观测覆盖：只有可信证据才算「看见」。两趟计算——先取可信并集，再把不可信观察里
    # 未被可信证据覆盖的部分单独列出，作为「有识别但不可采信」的间隙原因。
    covered = _union([(o.start_s, o.end_s) for o in selected if o.trusted])
    pieces = [(a, b, '未覆盖的时间段', False) for a, b in _subtract(start_s, end_s, _union(
        [(o.start_s, o.end_s) for o in selected]))]
    for o in selected:
        if not o.trusted:
            for a, b in _subtract(o.start_s, o.end_s, covered):
                pieces.append((a, b, o.status, o.action is not None))
    pieces.sort()
    spans, current = [], []
    for piece in pieces:
        if current and piece[0] > current[-1][1] + EPS:
            spans.append(current)
            current = []
        current.append(piece)
    if current:
        spans.append(current)
    blocking_gaps, blocking_starts = False, []
    for span in spans:
        # 连续的未观测段只有同时满足三条才算容忍：配置了上限、长度不超上限、段内没有隐藏的
        # 步骤候选（hint）。否则整段进 uncertain_intervals，并作为阻断性间隙影响前置判断。
        length = max(p[1] for p in span) - span[0][0]
        hint = any(p[3] for p in span)
        ok = plan.max_tolerated_gap_s is not None and not hint and length <= plan.max_tolerated_gap_s + EPS
        blocking_gaps = blocking_gaps or not ok
        if not ok:
            blocking_starts.append(span[0][0])
        for a, b, reason, _ in span:
            (tolerated if ok else uncertain).append({'start_s': a, 'end_s': b, 'reason': reason})

    candidates, origin = [], {}
    for o in selected:
        if not o.trusted or o.idle or o.action is None:
            continue
        if o.target is None:
            matches = match_steps(plan, o.action, o.subject, o.target_options)
            only = None
            if len(o.target_options) == 1:
                only = o.target_options[0]
            elif len(matches) == 1 and matches[0].infer_single_target and len(matches[0].targets) == 1:
                only = matches[0].targets[0]
            if only is not None:
                inferred = replace(o, target=only)
                origin[id(inferred)] = id(o)
                if id(o) in clipped_ids:
                    clipped_ids.add(id(inferred))
                o = inferred
        candidates.append(o)
    built = _build_occurrences(candidates, clipped_ids)
    kept = []
    for occ in built:
        step, why = _assign(plan, occ, review)
        if step is None:
            if why == 'unmatched':
                occ.decision = 'unmatched'
                if plan.strict_vocabulary:
                    uncertain.append({'start_s': occ.start_s, 'end_s': occ.end_s, 'reason': '未定义的动作标签'})
            else:
                occ.decision = 'review'
            continue
        occ.step = step
        if occ.conflicts:
            for c in occ.conflicts:
                review(step, c, occ)
        kept.append(occ)
    occurrences = sorted(kept, key=lambda o: (o.start_s, o.end_s))

    # 前置按「在本条发生开始前结束的有效发生」核对；按开始时间遍历可保证父步骤先定论。
    # 缺证据分两种：证据看不清 → 待复核；可能落在未观测时段（或轮中途开始）→ 也待复核，
    # 只有确认做过却没有对应前置，才判顺序异常。
    for occ in occurrences:
        if plan.order_mode != 'dependencies':
            break
        valid_before = [o for o in occurrences if o.validity == 'valid' and o.end_s <= occ.start_s + EPS]
        for p in occ.step.prerequisites:
            if p.scope == 'same_target':
                if occ.target is None:
                    occ.validity = 'uncertain_prerequisite'
                    occ.reasons.append(f'{occ.step.name}：无法按同一位置核对前置操作')
                    continue
                parents = [steps[k] for k in p.parents if occ.target in steps[k].coverage_targets]
                target = occ.target
            else:
                parents, target = [steps[k] for k in p.parents], None
            for parent in parents:
                if requirement_time(parent, valid_before, target) is not None:
                    continue
                relevant = [o for o in occurrences if o.step is parent and o.end_s <= occ.start_s + EPS
                            and (target is None or o.target in (None, target))]
                unclear = any(o.completed is None or o.validity == 'uncertain_prerequisite'
                              or (target is not None and o.target is None) for o in relevant)
                unseen = not cycle_start_observed or any(a < occ.start_s - EPS for a in blocking_starts)
                if unclear or (unseen and not relevant):
                    if occ.validity == 'valid':
                        occ.validity = 'uncertain_prerequisite'
                    occ.reasons.append(f'{occ.step.name}：前置操作完成证据不足' if unclear
                                       else f'{occ.step.name}：前置步骤{parent.name}可能发生在未观测时段')
                else:
                    occ.validity = 'wrong_order'
                    occ.reasons.append(f'{occ.step.name}开始前未完成前置步骤：{parent.name}')
    valid = [o for o in occurrences if o.validity == 'valid']
    for occ in occurrences:
        if occ.validity == 'valid':
            continue
        # 之后在同一位置的有效重做会取代这次早期操作：记为返工，而不是失败轮
        # （2026-10-16 的业务决定：早于前置的操作只要有效重做就不判异常）。
        redo = next((o for o in valid if o.step is occ.step and o.start_s > occ.start_s + EPS
                     and o.target == occ.target and _completes(occ.step, o)), None)
        if redo is not None:
            occ.decision = 'rework'
            rework.append({'label': occ.step.key, 'target_id': occ.target, 'start_s': occ.start_s,
                           'end_s': occ.end_s, 'redo_start_s': redo.start_s, 'redo_end_s': redo.end_s,
                           'reason': '；'.join(occ.reasons),
                           'message': f'{occ.step.name}：{occ.start_s:.3f}秒的操作未满足前置，已于{redo.start_s:.3f}秒返工'})
        elif occ.validity == 'wrong_order':
            occ.decision = 'wrong_order'
            parent_msgs = [r for r in occ.reasons if '前置步骤' in r]
            for message in dict.fromkeys(parent_msgs):
                issues.append({'type': 'wrong_order', 'label': occ.step.key, 'target_id': occ.target,
                               'start_s': occ.start_s, 'end_s': occ.end_s, 'message': message})
        else:
            occ.decision = 'review'
            for reason in dict.fromkeys(occ.reasons):
                review(occ.step, reason, occ)

    results, performed_all = [], True
    for s in plan.steps:
        mine = [o for o in occurrences if o.step is s]
        done_at = requirement_time(s, valid)
        performed_at = requirement_time(s, mine)
        complete_valid = [o for o in valid if o.step is s and _completes(s, o)]
        results.append({'label': s.key, 'action': s.name, 'completed': done_at is not None,
                        'completed_at_s': done_at, 'performed': performed_at is not None,
                        'required_targets': list(s.coverage_targets),
                        'observed_targets': sorted({o.target for o in complete_valid if o.target is not None}),
                        'required_units': s.required_units,
                        'observed_units': max((o.units for o in complete_valid if o.units is not None), default=None)})
        performed_all = performed_all and performed_at is not None
        if done_at is None:
            for o in mine:
                if o.measurement and s.measurement and s.measurement.get('required_for_completion') \
                        and o.measurement.get('value') is not None and o.measurement.get('value') != s.measurement.get('value'):
                    issues.append({'type': 'measurement_mismatch', 'label': s.key, 'target_id': o.target,
                                   'start_s': o.start_s, 'end_s': o.end_s,
                                   'message': f'{s.name}：测量值 {o.measurement.get("value")} 与要求 {s.measurement.get("value")} 不符'})
        if mine and performed_at is None and plan.has_requirements:
            gaps = any(o.completed is None or o.clipped
                       or (s.coverage_targets and o.completed is True and o.target is None)
                       or (s.required_units and o.completed is True and o.units is None)
                       or (s.measurement and s.measurement.get('required_for_completion') and o.completed is True
                           and (o.measurement or {}).get('verification') not in MEASUREMENT_SOURCES)
                       or not _source_ok(s, o)
                       for o in mine)
            if any(not _source_ok(s, o) for o in mine):
                review(s, f'{s.name}：该项需{"／".join(s.evidence_sources)}确认，现有证据只作提示', None)
            if gaps:
                review(s, f'{s.name}：完成状态、位置覆盖、数量或测量证据不足', None)
            else:
                issues.append({'type': 'incomplete_requirement', 'label': s.key,
                               'message': f'{s.name}：必做项尚未全部完成'})
        for o in mine:
            if o.decision:
                continue
            if done_at is not None and o.end_s > done_at + EPS:
                o.decision = 'extra'
            else:
                o.decision = 'accepted'

    observed = [o.step.key for o in occurrences]
    present = {o.step.key for o in occurrences}
    expected = [s.key for s in plan.steps]
    missing = [k for k in expected if k not in present]
    for k in missing:
        issues.append({'type': 'missing_step', 'label': k, 'message': f'缺少步骤：{steps[k].name}'})
    if plan.order_mode == 'strict':
        first_order = list(dict.fromkeys(observed))
        present_expected = [k for k in expected if k in present]
        ranks = {k: i for i, k in enumerate(expected)}
        if first_order != present_expected or any(ranks[b] < ranks[a] for a, b in zip(observed, observed[1:])):
            issues.append({'type': 'wrong_order', 'message': '步骤顺序与 SOP 不符', 'observed_order': observed})
    if not plan.allow_repeats:
        counts = {}
        for o in occurrences:
            counts[(o.step.key, o.target)] = counts.get((o.step.key, o.target), 0) + 1
        for (k, target), count in counts.items():
            if count > 1:
                issues.append({'type': 'repeated_step', 'label': k, 'target_id': target, 'count': count,
                               'message': f'步骤重复：{steps[k].name}'})
    timeline = []
    for o in occurrences:
        duration = o.end_s - o.start_s
        first = o.observations[0]
        scores = [x.confidence for x in o.observations if x.confidence is not None]
        timeline.append({'label': o.step.label if o.step.label is not None else o.step.key, 'step': o.step.key,
                         'action': o.step.name, 'start_s': o.start_s, 'end_s': o.end_s, 'duration_s': round(duration, 6),
                         'confidence': min(scores) if scores else None,
                         'status': first.status if len({x.status for x in o.observations}) == 1 else 'merged',
                         'source_video': source, 'target_id': o.target, 'completed_units': o.units,
                         'completed': o.completed, 'providers': sorted({x.provider for x in o.observations if x.provider}),
                         'decision': o.decision})
        for key, issue_type, compare in (('min_duration_s', 'too_short', lambda a, b: a < b),
                                         ('max_duration_s', 'timeout', lambda a, b: a > b)):
            bound = getattr(o.step, key)
            if bound is not None and compare(duration, bound):
                issues.append({'type': issue_type, 'label': o.step.key, 'start_s': o.start_s, 'end_s': o.end_s,
                               'duration_s': duration, 'limit_s': bound, 'message': f'{o.step.name}耗时不符合{key}'})
    decisions, candidate_counts = {}, {s.key: 0 for s in plan.steps}
    for occ in built:
        for i, o in enumerate(occ.observations):
            decisions[origin.get(id(o), id(o))] = ('duplicate' if i and occ.decision in ('accepted', 'extra') else occ.decision,
                                occ.step.key if occ.step else None)
    for entry in log:
        o = entry.pop('_obs', None)
        if o is None:
            continue
        if id(o) in decisions:
            decision, step_key = decisions[id(o)]
            entry.update(decision=decision, step=step_key, message=_DECISION_TEXT.get(decision, ''))
        elif not o.trusted:
            entry.update(decision='candidate', message='候选或未确认证据，不作为完成依据')
            if o.action is not None and not o.idle:
                options = (o.target,) if o.target is not None else o.target_options
                matches = match_steps(plan, o.action, o.subject, options)
                if len(matches) == 1:
                    entry['step'] = matches[0].key
                    candidate_counts[matches[0].key] += 1
        elif o.idle or o.action is None:
            entry.update(decision='observed', message='已观测，无工序动作')
        else:
            entry.update(decision='unmatched', message='没有匹配的工序实例或目标绑定')
    uncertain.sort(key=lambda u: (u['start_s'], u['end_s']))
    requirement_results = results if plan.has_requirements else []
    all_completed = all(r['completed'] for r in results) if plan.has_requirements else not missing
    step_status = {}
    for s, r in zip(plan.steps, results):
        mine = [o for o in occurrences if o.step is s]
        if r['completed'] and (plan.has_requirements or mine):
            status = 'complete'
        elif step_review[s.key]:
            status = 'review'
        elif mine:
            status = 'partial'
        elif not closed:
            status = 'waiting'
        else:
            status = 'unknown' if blocking_gaps else 'missing'
        step_status[s.key] = {'status': status, 'reasons': list(dict.fromkeys(step_review[s.key])),
                              'candidates': candidate_counts[s.key]}
    issues = merge_repeats(issues)
    if closed and plan.unrecognised and not issues and not uncertain:
        # 查到的都通过，但还有工序识别不了：不能替它们作保，整批转待复核（2026-12-29 业务决定）
        uncertain.append({'start_s': start_s, 'end_s': end_s, 'reason':
                          f'已检查的 {len(plan.steps)} 道工序都通过；{"、".join(plan.unrecognised)}还不能识别，需人工确认'})
    if not closed:
        status = 'RUNNING'
    else:
        status = 'INDETERMINATE' if uncertain else ('FAIL' if issues else 'PASS')
    return {
        'next_steps': next_steps(plan, results, valid) if plan.has_requirements else [],
        'status': status, 'closed': closed, 'expected_order': expected, 'observed_order': observed,
        'missing_steps': missing, 'timeline': timeline, 'issues': issues, 'uncertain_intervals': uncertain,
        'tolerated_gaps': tolerated, 'rework': rework, 'order_mode': plan.order_mode,
        'requirements': requirement_results, 'all_required_completed': all_completed,
        'all_required_performed': performed_all if plan.has_requirements else not missing,
        'completion_time_s': max((r['completed_at_s'] for r in results), default=None)
            if plan.has_requirements and all_completed else None,
        'step_status': step_status, 'log': log,
        'plan': {'recipe_id': plan.recipe_id, 'recipe_version': plan.recipe_version,
                 'binding_id': plan.binding_id, 'binding_version': plan.binding_version,
                 'max_tolerated_gap_s': plan.max_tolerated_gap_s, 'unrecognised': list(plan.unrecognised)},
    }


# 处理结果的中文说明，随每条观察一起返回给页面／记录。
_DECISION_TEXT = {
    'accepted': '已采纳为完成证据', 'extra': '该实例要求已满足；额外动作保留，不扩充完成要求',
    'duplicate': '与同一次动作的其他证据合并，不重复计数', 'rework': '未满足前置的早期操作，已被后续返工取代',
    'wrong_order': '开始前未完成前置步骤', 'review': '证据不足，需复核', 'unmatched': '没有匹配的工序实例或目标绑定',
    'unbound_target': '目标不在本工位绑定内',
}
