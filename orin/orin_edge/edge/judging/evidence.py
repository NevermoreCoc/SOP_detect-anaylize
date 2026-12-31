"""单次发生是否构成完成证据、完成要求时刻与步骤归属。"""
from __future__ import annotations

from edge.judging.models import EPS, MEASUREMENT_SOURCES


def _measurement_ok(step, occ):
    """测量要求是否满足：步骤没要求测量（或测量不是完成条件）时直接通过。

    要求为完成条件时，测量值必须由可用来源（manual／device）核实，且与工艺要求的数值一致。
    """
    rule = step.measurement
    if not rule or not rule.get('required_for_completion'):
        return True
    m = occ.measurement or {}
    return m.get('verification') in MEASUREMENT_SOURCES and m.get('value') == rule.get('value')


def _source_ok(step, occ):
    """证据来源是否够用：步骤没限定来源时通过；限定了（例如只认 'manual'）时需有该来源的已完成观察。"""
    if not step.evidence_sources:
        return True
    return any(o.status in step.evidence_sources and o.completed is True for o in occ.observations)


def _completes(step, occ):
    """这一次发生本身能否算完成证据。

    三值逻辑：completed 为 True 直接算完成；为 None 时，只有该步骤没有「明说才成立」的要求
    （needs_explicit 为假）才默认算完成；为 False 一律不算。并且还要通过来源与测量两道校验。
    """
    if not _source_ok(step, occ):
        return False
    if occ.completed is True:
        ok = True
    else:
        ok = occ.completed is None and not step.needs_explicit
    return ok and _measurement_ok(step, occ)


def requirement_time(step, occurrences, target=None, before=None):
    """步骤的完成要求（或其中某一个目标的要求）最早满足的时刻；未满足返回 None。

    step: 目标步骤；occurrences: 可用的发生列表（调用方决定只传「有效」的还是全部）。
    target: 只核对某一个物理目标；None 时按步骤的 coverage_targets 逐个核对。
    before: 只考虑在该时刻之前结束的证据，用来核对「前置是否在本操作开始前已完成」。
    判定思路：位置覆盖逐个目标取最早满足时刻并取最大者（全部覆盖才算满足）；有次数要求时还要有
    一次达到 required_units 的观察；两者都没有时只看是否有任意一次完成。
    返回：作为满足时刻的最大值（秒，float），或 None。
    """
    matches = [o for o in occurrences if o.step is step and _completes(step, o)
               and (before is None or o.end_s <= before + EPS)]
    targets = [target] if target is not None else list(step.coverage_targets)
    times = []
    for identity in targets:
        found = [o.end_s for o in matches if o.target == identity]
        if not found:
            return None
        times.append(min(found))
    if step.required_units is not None:
        found = [o.end_s for o in matches if o.units is not None and o.units >= step.required_units
                 and (target is None or o.target == target)]
        if not found:
            return None
        times.append(min(found))
    if not targets and step.required_units is None:
        if not matches:
            return None
        times.append(min(o.end_s for o in matches))
    return max(times)


def merge_repeats(issues):
    """把持续存在的同一个违规合并成一条：同步骤、同目标、同缺失前置的反复违规只报一次，带次数与整段跨度。

    思路（思路来自 EricPomerantz/SOP sop/tracker.py `_Streak.fired`，commit 3f004fd）：
    违规在持续发生时报一次，而不是每次尝试都报。只处理 wrong_order 类型且带 label 的问题，
    其余问题原样返回。返回新的问题列表（同一 key 复用同一个 dict，count 累加，end_s 取最大值）。
    """
    out, seen = [], {}
    for issue in issues:
        if issue['type'] != 'wrong_order' or 'label' not in issue:
            out.append(issue)
            continue
        key = (issue['label'], issue.get('target_id'), issue['message'])
        if key not in seen:
            seen[key] = {**issue, 'count': 1}
            out.append(seen[key])
            continue
        first = seen[key]
        first['count'] += 1
        first['end_s'] = max(first['end_s'], issue['end_s'])
    return out


def next_steps(plan, results, valid):
    """尚未完成、且前置已满足的步骤，附上此刻可以做的开放目标。

    strict 顺序下只返回第一个未完成步骤；dependencies 下逐个检查：全部前置类前置必须已完成，
    对应位置类前置要求该目标的前置已满足（否则该目标不算就绪）。
    返回：[{'label': step.key, 'action': step.name, 'targets': [...]}]，供页面提示操作员下一步做什么
    （PREGO 的 anticipated step、EricPomerantz/SOP 的 eligible_steps 同类）。
    """
    done = {r['label']: r for r in results}
    out = []
    for s in plan.steps:
        result = done[s.key]
        if result['completed']:
            continue
        open_targets = [t for t in s.coverage_targets if t not in result['observed_targets']]
        if plan.order_mode == 'strict':
            out.append({'label': s.key, 'action': s.name, 'targets': open_targets})
            break
        if plan.order_mode != 'dependencies':
            continue
        if any(done[k]['completed_at_s'] is None for p in s.prerequisites if p.scope != 'same_target' for k in p.parents):
            continue
        same = [plan.step(k) for p in s.prerequisites if p.scope == 'same_target' for k in p.parents]
        ready = [t for t in open_targets
                 if all(t not in parent.coverage_targets or requirement_time(parent, valid, t) is not None for parent in same)]
        if same and open_targets and not ready:
            continue
        out.append({'label': s.key, 'action': s.name, 'targets': ready if same else open_targets})
    return out


def match_steps(plan, action, subject, target_options=()):
    """动作与对象都匹配的候选步骤；给了候选目标时，只留下与其中之一有交集的步骤。

    target_options 为空表示不按位置过滤（位置未知时的保守匹配）；不做任何合并或裁决。
    返回：Step 列表。
    """
    found = [s for s in plan.steps if s.action == action and s.subject == subject]
    if target_options:
        found = [s for s in found if not s.targets or set(s.targets) & set(target_options)]
    return found


def _assign(plan, occ, review):
    """给一次发生确定归属的步骤。

    有具体目标时：目标在绑定内且只命中一个步骤就采用；只命中一个候选但目标越界则记一次复核
    （'unbound_target'）；多个候选说明无法确定归属，放弃。目标未知时：候选唯一就直接采用，
    否则把所有候选都登记为「缺少物理位置，无法确定属于哪个实例」，返回 'ambiguous'。
    review: 记录复核原因的回调（签名 review(step, reason, occ)）。
    返回：(Step 或 None, 原因码 'unmatched'／'unbound_target'／'ambiguous'／'')。
    """
    candidates = match_steps(plan, occ.action, occ.subject, () if occ.target is not None else occ.target_options)
    if not candidates:
        return None, 'unmatched'
    if occ.target is not None:
        bound = [s for s in candidates if not s.targets or occ.target in s.targets]
        if len(bound) == 1:
            return bound[0], ''
        if len(candidates) == 1:
            review(candidates[0], f'目标 {occ.target} 不在本工位绑定内', occ)
            return candidates[0], 'unbound_target'
        return None, 'unbound_target'
    if len(candidates) == 1:
        return candidates[0], ''
    for s in candidates:
        review(s, '缺少物理位置，无法确定属于哪个实例', occ)
    return None, 'ambiguous'
