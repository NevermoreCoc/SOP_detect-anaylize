"""The single SOP judgment kernel shared by CLI reports and the platform prototype.

A plan says what must happen (compiled from a legacy label config or from a
recipe + station binding). Observations say what a source saw. Observations
never carry a recipe version: the run fixes the plan snapshot, the source and
the time window. Unobserved time is never treated as idle or as "not done".
No computer-vision dependencies.
"""
import math
from dataclasses import dataclass, field, replace

EPS = 1e-6
SCOPES = ('all', 'same_target')
MEASUREMENT_SOURCES = ('manual', 'device')


@dataclass(frozen=True)
class Prerequisite:
    parents: tuple
    scope: str = 'all'


@dataclass(frozen=True)
class Step:
    key: object                    # int label for legacy configs, instance id for recipes
    name: str
    action: str
    subject: str | None = None
    targets: tuple = ()            # physical targets this step may act on
    coverage_targets: tuple = ()   # targets that must each be completed
    required_units: int | None = None
    requires_completion: bool = False
    prerequisites: tuple = ()
    measurement: dict | None = None   # {'value','unit','required_for_completion'}
    infer_single_target: bool = False  # binding resolves location when only one target is bound
    evidence_sources: tuple = ()       # if set, only these statuses (e.g. 'manual') can confirm completion
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    label: int | None = None

    @property
    def needs_explicit(self):
        return bool(self.requires_completion or self.coverage_targets or self.required_units)


@dataclass(frozen=True)
class Plan:
    name: str
    steps: tuple
    order_mode: str = 'dependencies'
    allow_repeats: bool = True
    max_tolerated_gap_s: float | None = None
    strict_vocabulary: bool = False   # True: an unknown trusted action needs review
    has_requirements: bool = True
    recipe_id: str | None = None
    recipe_version: int | None = None
    binding_id: str | None = None
    binding_version: int | None = None
    sources: tuple = ()

    def step(self, key):
        return next(s for s in self.steps if s.key == key)


@dataclass(frozen=True)
class Observation:
    source: str
    start_s: float
    end_s: float
    action: str | None             # None: nothing recognized (no hand, unknown, warming up)
    subject: str | None = None
    target: str | None = None
    trusted: bool = True           # untrusted observations never become completion evidence
    idle: bool = False             # trusted background evidence
    status: str = 'manual'
    confidence: float | None = None
    completed: bool | None = None
    units: int | None = None       # cumulative count explicitly observed within this occurrence
    provider: str = ''
    measurement: dict | None = None
    label: int | None = None
    id: str | None = None
    # Targets the action may be at when the exact one is unknown (e.g. "one of
    # the two couplings" from the wrench-head type); never treated as coverage.
    target_options: tuple = ()


@dataclass
class Occurrence:
    step: Step | None
    action: str
    subject: str | None
    target: str | None
    start_s: float
    end_s: float
    completed: bool | None
    units: int | None
    measurement: dict | None
    observations: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    clipped: bool = False
    validity: str = 'valid'        # valid | wrong_order | uncertain_prerequisite
    reasons: list = field(default_factory=list)
    decision: str = ''
    target_options: tuple = ()


def validate_plan(plan):
    """Return a list of readable problems; an empty list means the plan can run."""
    errors = []
    if plan.order_mode not in ('strict', 'dependencies'):
        errors.append('order_mode 必须为 strict 或 dependencies')
    if plan.max_tolerated_gap_s is not None and (
            not isinstance(plan.max_tolerated_gap_s, (int, float)) or isinstance(plan.max_tolerated_gap_s, bool)
            or not math.isfinite(plan.max_tolerated_gap_s) or plan.max_tolerated_gap_s < 0):
        errors.append('最大容忍间隙必须为非负秒数，或留空表示任何间隙都需复核')
    if not plan.steps:
        return errors + ['至少需要一个步骤']
    keys = [s.key for s in plan.steps]
    if len(set(keys)) != len(keys):
        errors.append('步骤或原子实例标识重复')
    lookup = {s.key: s for s in plan.steps}
    for s in plan.steps:
        if not s.action:
            errors.append(f'{s.key} 缺少动作')
        if len(set(s.targets)) != len(s.targets) or not set(s.coverage_targets) <= set(s.targets):
            errors.append(f'{s.key} 的目标必须不重复，且需覆盖的目标属于可操作目标')
        if s.required_units is not None and (type(s.required_units) is not int or s.required_units < 1):
            errors.append(f'{s.key} 的次数必须为正整数')
        for p in s.prerequisites:
            if p.scope not in SCOPES or not p.parents:
                errors.append(f'{s.key} 的前置条件无效')
                continue
            if any(parent not in lookup for parent in p.parents):
                errors.append(f'{s.key} 的前置实例不存在')
                continue
            if p.scope == 'same_target':
                if not s.targets:
                    errors.append(f'{s.key} 没有目标，不能使用对应位置前置')
                for target in s.targets:
                    owners = [k for k in p.parents if target in lookup[k].coverage_targets]
                    if len(owners) != 1:
                        errors.append(f'{s.key} 的目标 {target} 必须唯一对应一个前置实例的必做目标')
                # A parent covering none of the targets would be skipped at judgment time, silently
                # dropping the prerequisite (e.g. a count step such as dipping); refuse it here.
                for parent in p.parents:
                    if not set(lookup[parent].coverage_targets) & set(s.targets):
                        errors.append(f'{s.key} 的对应位置前置 {parent} 不覆盖本实例的任何目标，前置会被忽略；请改用全部完成在前')
    # One observation must map to at most one step: same action and object
    # type may only repeat across disjoint targets.
    groups = {}
    for s in plan.steps:
        groups.setdefault((s.action, s.subject), []).append(s)
    for (action, subject), members in groups.items():
        if len(members) < 2:
            continue
        seen = set()
        for s in members:
            if not s.targets or seen & set(s.targets):
                errors.append(f'动作 {action}／对象 {subject} 对应多个实例且目标重叠，无法确定证据归属；请区分对象或目标')
                break
            seen |= set(s.targets)
    visiting, done = set(), set()

    def visit(key):
        if key in visiting:
            errors.append('前置条件存在环路')
            return
        if key in done:
            return
        visiting.add(key)
        for p in lookup[key].prerequisites:
            for parent in p.parents:
                if parent in lookup:
                    visit(parent)
        visiting.discard(key)
        done.add(key)

    for key in keys:
        visit(key)
    return list(dict.fromkeys(errors))


def _clip(observation, start_s, end_s):
    clipped = observation.start_s < start_s - EPS or observation.end_s > end_s + EPS
    result = replace(observation, start_s=max(start_s, observation.start_s), end_s=min(end_s, observation.end_s))
    if clipped:
        # A partially seen action cannot prove completion or a count.
        result = replace(result, completed=None, units=None)
    return result, clipped


def _union(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1] + EPS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _subtract(start, end, covered):
    pieces, cursor = [], start
    for a, b in covered:
        if b <= cursor + EPS or a >= end - EPS:
            continue
        if a > cursor + EPS:
            pieces.append((cursor, min(a, end)))
        cursor = max(cursor, b)
    if cursor < end - EPS:
        pieces.append((cursor, end))
    return pieces


def _merge_values(values, name, conflicts):
    known = {v for v in values if v is not None}
    if len(known) > 1:
        conflicts.append(f'不同证据来源对{name}结论不一致')
        return None
    return next(iter(known), None)


def _build_occurrences(observations, clipped_ids):
    """Merge observations of one action at one target that overlap in time.

    Overlap means two sources (or two chunks) saw the same physical action, so
    they form one occurrence. Touching chunks merge only when neither claims
    completion, matching how a segmenter splits one action. Unknown/idle time
    between chunks is a boundary and is never bridged.
    """
    occurrences = []
    ordered = sorted(observations, key=lambda o: (o.start_s, o.end_s))
    for o in ordered:
        key = (o.action, o.subject, o.target, o.target_options)
        merged = False
        for occ in reversed(occurrences):
            if (occ.action, occ.subject, occ.target, occ.target_options) != key:
                continue
            overlaps = o.start_s < occ.end_s - EPS
            touches = abs(o.start_s - occ.end_s) <= EPS and all(
                x.completed is None for x in occ.observations) and o.completed is None
            if overlaps or touches:
                occ.observations.append(o)
                occ.end_s = max(occ.end_s, o.end_s)
                merged = True
            break
        if not merged:
            occurrences.append(Occurrence(None, o.action, o.subject, o.target, o.start_s, o.end_s,
                                          None, None, None, [o], target_options=o.target_options))
    for occ in occurrences:
        occ.completed = _merge_values([o.completed for o in occ.observations], '完成状态', occ.conflicts)
        occ.units = _merge_values([o.units for o in occ.observations], '完成数量', occ.conflicts)
        occ.measurement = next((o.measurement for o in occ.observations if o.measurement), None)
        occ.clipped = any(id(o) in clipped_ids for o in occ.observations)
    return occurrences


def _measurement_ok(step, occ):
    rule = step.measurement
    if not rule or not rule.get('required_for_completion'):
        return True
    m = occ.measurement or {}
    return m.get('verification') in MEASUREMENT_SOURCES and m.get('value') == rule.get('value')


def _source_ok(step, occ):
    if not step.evidence_sources:
        return True
    return any(o.status in step.evidence_sources and o.completed is True for o in occ.observations)


def _completes(step, occ):
    """Whether this occurrence, by itself, counts as completion evidence."""
    if not _source_ok(step, occ):
        return False
    if occ.completed is True:
        ok = True
    else:
        ok = occ.completed is None and not step.needs_explicit
    return ok and _measurement_ok(step, occ)


def requirement_time(step, occurrences, target=None, before=None):
    """Earliest time the step's requirement (or one target of it) is met, else None."""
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
    """One entry per continuing violation: repeated out-of-order attempts at the same step,
    target and missing prerequisite become one issue with a count and the whole span.

    After EricPomerantz/SOP sop/tracker.py `_Streak.fired` (commit 3f004fd): a
    violation that goes on is reported once, not at every attempt.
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
    """Unfinished steps whose prerequisites are complete, with the open targets each may act on now.

    In strict order only the first unfinished step. Lets a page show what the
    operator may do next (PREGO's anticipated step; EricPomerantz/SOP eligible_steps).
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
    """Steps an action could belong to; target options narrow it to steps bound to one of them."""
    found = [s for s in plan.steps if s.action == action and s.subject == subject]
    if target_options:
        found = [s for s in found if not s.targets or set(s.targets) & set(target_options)]
    return found


def _assign(plan, occ, review):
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


def evaluate(plan, observations, source, start_s, end_s, closed=True, cycle_start_observed=True):
    """Assess one run (one cycle window of one source) against a plan snapshot.

    cycle_start_observed=False marks a window that starts mid-cycle: a missing
    prerequisite may have happened before it, so it cannot be an order error.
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
        step_review[step.key].append(reason)
        if blocking:
            uncertain.append({'start_s': occ.start_s if occ else start_s, 'end_s': occ.end_s if occ else end_s,
                              'reason': reason, 'step': step.key})

    # Observation coverage: only trusted evidence counts as "seen".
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
        # A contiguous unobserved span is tolerated only when a limit is
        # configured, it is short enough, and no step candidate hides in it.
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

    # Prerequisites are checked against valid occurrences that ended before
    # this one started; processing by start time makes parents final first.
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
        # A later valid redo at the same place supersedes the early attempt:
        # recorded as rework, not as a failed cycle (user decision 2026-10-16).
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
                 'max_tolerated_gap_s': plan.max_tolerated_gap_s},
    }


_DECISION_TEXT = {
    'accepted': '已采纳为完成证据', 'extra': '该实例要求已满足；额外动作保留，不扩充完成要求',
    'duplicate': '与同一次动作的其他证据合并，不重复计数', 'rework': '未满足前置的早期操作，已被后续返工取代',
    'wrong_order': '开始前未完成前置步骤', 'review': '证据不足，需复核', 'unmatched': '没有匹配的工序实例或目标绑定',
    'unbound_target': '目标不在本工位绑定内',
}


def compile_legacy(config):
    """Compile a label-based sop.json (model label = step) into a plan."""
    labels = config['labels']
    steps = []
    for s in config['steps']:
        label = s['label']
        targets = tuple(s.get('required_targets', []))
        steps.append(Step(
            key=label, name=labels[str(label)], action=f'label:{label}', targets=targets, coverage_targets=targets,
            required_units=s.get('required_units'), requires_completion=bool(s.get('requires_completion', False)),
            prerequisites=tuple(Prerequisite((p['label'],), p.get('scope', 'all')) for p in s.get('prerequisites', [])),
            min_duration_s=s.get('min_duration_s'), max_duration_s=s.get('max_duration_s'), label=label,
            evidence_sources=tuple(s.get('evidence_sources', ()))))
    has_requirements = config.get('order_mode') == 'dependencies' or any(
        s.get('required_targets') or s.get('required_units') or s.get('requires_completion') for s in config['steps'])
    return Plan(name=config.get('name', ''), steps=tuple(steps), order_mode=config.get('order_mode', 'strict'),
                allow_repeats=config.get('allow_repeats', False),
                max_tolerated_gap_s=config.get('max_tolerated_gap_s'), strict_vocabulary=True,
                has_requirements=has_requirements)


def legacy_observation(event, config):
    """Turn a label event (manual/rule/model) into an observation."""
    threshold = config.get('confidence_threshold', 0.7)
    idle_label = config.get('idle_label', 0)
    trusted = event.status in ('manual', 'rule') or (
        event.status == 'predicted' and event.confidence is not None and event.confidence >= threshold)
    idle = trusted and event.label == idle_label
    action = None if event.label is None or event.label == idle_label else f'label:{event.label}'
    return Observation(event.source_video, event.start_s, event.end_s, action, target=event.target_id,
                       trusted=trusted, idle=idle, status=event.status, confidence=event.confidence,
                       completed=event.completed, units=event.completed_units, provider=event.status,
                       label=event.label)


def compile_recipe(recipe, binding, atoms):
    """Compile a recipe (atoms → instances → cards) with a separate station binding."""
    errors = recipe_errors(recipe, binding, atoms)
    if errors:
        raise ValueError('；'.join(errors))
    roles = binding['roles']
    steps = []
    for card in recipe['cards']:
        for c in card['checks']:
            targets = tuple(roles[c['targets']])
            req = c['requirement']
            measurement = c.get('measurement')
            steps.append(Step(
                key=c['id'], name=f"{card['title']} / {atoms[c['atom']]['name']}", action=c['atom'],
                subject=c['subject'], targets=targets, coverage_targets=targets if req['type'] == 'coverage' else (),
                required_units=req.get('count') if req['type'] == 'count' else None, requires_completion=True,
                infer_single_target=True, evidence_sources=tuple(c.get('evidenceSources', ())),
                prerequisites=tuple(Prerequisite(tuple(d['from']), d['scope']) for d in c.get('requires', [])),
                measurement=None if not measurement else {
                    'value': measurement.get('value'), 'unit': measurement.get('unit'),
                    'required_for_completion': bool(measurement.get('requiredForCompletion'))}))
    return Plan(name=recipe.get('title', recipe['id']), steps=tuple(steps),
                order_mode=recipe.get('orderMode', 'dependencies'), allow_repeats=recipe.get('allowRepeats', True),
                max_tolerated_gap_s=recipe.get('maxToleratedGapS'), strict_vocabulary=False, has_requirements=True,
                recipe_id=recipe['id'], recipe_version=recipe['version'], binding_id=binding['id'],
                binding_version=binding['version'], sources=tuple(s['id'] for s in binding.get('sources', [])))


def recipe_errors(recipe, binding, atoms):
    errors = []
    # v3 recipes / v2 bindings add recognition configuration, which recognition_engine validates.
    if recipe.get('schemaVersion') not in ('sop.recipe.v2', 'sop.recipe.v3'):
        errors.append('不支持的工艺格式')
    if binding.get('schemaVersion') not in ('sop.binding.v1', 'sop.binding.v2'):
        errors.append('不支持的工位绑定格式')
    if not recipe.get('id') or type(recipe.get('version')) is not int:
        errors.append('工艺标识或版本缺失')
    if not binding.get('id') or type(binding.get('version')) is not int:
        errors.append('工位绑定标识或版本缺失')
    if binding.get('recipeId') != recipe.get('id'):
        errors.append('工位绑定不属于该工艺')
    cards = recipe.get('cards')
    if not isinstance(cards, list) or not cards:
        return errors + ['至少需要一张工序卡片']
    card_ids = [c.get('id') for c in cards]
    if len(set(card_ids)) != len(card_ids):
        errors.append('卡片标识重复')
    roles = binding.get('roles', {})
    for card in cards:
        for c in card.get('checks', []):
            cid = c.get('id')
            if c.get('atom') not in atoms:
                errors.append(f'{cid} 引用未知动作')
            if c.get('targets') not in recipe.get('roles', {}):
                errors.append(f'{cid} 的目标角色未在工艺中声明')
            elif not roles.get(c['targets']):
                errors.append(f'{cid} 的目标角色 {c["targets"]} 未在工位绑定中对应物理目标')
            req = c.get('requirement') or {}
            if not c.get('subject') or req.get('type') not in ('coverage', 'count'):
                errors.append(f'{cid} 的对象或完成条件缺失')
            if req.get('type') == 'count' and (type(req.get('count')) is not int or req['count'] < 1):
                errors.append(f'{cid} 的次数必须为正整数')
            standard = c.get('standardS')
            if standard is not None and (type(standard) not in (int, float) or not standard > 0):
                errors.append(f'{cid} 的标准耗时必须是正数（秒），不填则留空')
            for d in c.get('requires', []):
                if not isinstance(d.get('from'), list) or d.get('scope') not in SCOPES:
                    errors.append(f'{cid} 的前置条件无效')
    if errors:
        return list(dict.fromkeys(errors))
    targets = tuple(roles[c['targets']] for card in cards for c in card['checks'])
    if any(len(set(t)) != len(t) for t in targets):
        errors.append('目标组中的物理目标不能重复')
    plan = Plan(name='', steps=tuple(
        Step(key=c['id'], name=c['id'], action=c['atom'], subject=c['subject'], targets=tuple(roles[c['targets']]),
             coverage_targets=tuple(roles[c['targets']]) if c['requirement']['type'] == 'coverage' else (),
             required_units=c['requirement'].get('count') if c['requirement']['type'] == 'count' else None,
             prerequisites=tuple(Prerequisite(tuple(d['from']), d['scope']) for d in c.get('requires', [])))
        for card in cards for c in card['checks']),
        max_tolerated_gap_s=recipe.get('maxToleratedGapS'), order_mode=recipe.get('orderMode', 'dependencies'))
    return list(dict.fromkeys(errors + validate_plan(plan)))
