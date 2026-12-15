"""唯一判定内核：把「计划」与「观察」比对，产出一轮工序的判定结果。

职责：给定计划快照（plan，由旧标签配置或工艺 + 工位绑定编译而来）与某一来源、某一时间窗内的
观察（observations），判定每个步骤的完成情况、顺序问题、返工、待复核以及下一步可做项。
输入输出：入参是 Plan 与 Observation 序列加一轮的起止时间；出参是纯 dict（`status`、
`requirements`、`issues`、`rework`、`uncertain_intervals`、`tolerated_gaps`、`next_steps`、
`timeline`、`log` 等），看板、轮记录与上报只读消费，不另做判定。
判定口径：
- 前置：前置步骤必须在本次操作开始前已完成；早于前置的操作若之后在同一位置有效重做，
  记为「返工」，不判异常；前置可能发生在未观测时段则转「待复核」，不判顺序异常。
- 数量：只认同一次观察内明确完成的累计数，不同片段／来源不相加；同动作同目标的重叠证据合并成一次。
- 间隙：未观测时段从不视为空闲或「没做」；只有配置了容忍上限、间隙足够短、其中没有隐藏的候选时才算容忍。
- 待复核：证据冲突、完成状态／位置／数量／测量不足、未知动作等一律进 `uncertain_intervals`，宁可复核不误判。
边界：只做判定，不读视频、不做识别、不依赖任何计算机视觉库文件；观察里的工艺版本不参与判定，
计划快照与来源、时间窗由调用方固定。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

EPS = 1e-6
SCOPES = ('all', 'same_target')
MEASUREMENT_SOURCES = ('manual', 'device')


@dataclass(frozen=True)
class Prerequisite:
    """一个前置条件：本步骤开始前必须已完成的父步骤。

    parents: 父步骤 key 的元组，必须全部满足（没有「任一即可」的语义）。
    scope: 'all' 只看父步骤整体是否完成，与位置无关；'same_target' 按同一物理目标逐一核对，
        要求父步骤的必做目标覆盖本步骤的该目标（该约束在 validate_plan 里校验）。
    """

    parents: tuple
    scope: str = 'all'


@dataclass(frozen=True)
class Step:
    """计划里的一个步骤：由一个工艺检查项（或旧标签）编译而来。

    key: 唯一标识；旧标签配置里是整数标签，工艺配方里是检查项 id。
    name: 展示名，判定结果与问题文本都用它。
    action / subject: 动作名与作用对象，判定的第一步就是把观察按这两者归属到步骤。
    targets: 本步骤可能作用的物理目标（工位绑定解析后的目标名）。
    coverage_targets: 必须逐个完成的目标；为空表示不考核位置覆盖。
    required_units: 次数类要求的最少数量；None 表示不限次数。
    requires_completion: True 时必须有明确完成证据，不接受「无完成标志」的推测。
    prerequisites: 前置条件元组，元素为 Prerequisite。
    measurement: 测量要求 {'value','unit','required_for_completion'}；None 表示不限。
    infer_single_target: 绑定只解析出一个目标时，允许据此补出观察缺失的位置。
    evidence_sources: 若非空，只有这些来源（例如 'manual'）的状态能确认完成，其余只作提示。
    min_duration_s / max_duration_s: 单次持续时间的上下限，超界只报提示类问题，不影响完成判定。
    label: 展示用的旧标签编号。
    """

    key: object                    # 旧标签配置用整数标签，工艺配方用实例 id
    name: str
    action: str
    subject: str | None = None
    targets: tuple = ()            # 本步骤可能作用的物理目标
    coverage_targets: tuple = ()   # 必须逐个完成的目标
    required_units: int | None = None
    requires_completion: bool = False
    prerequisites: tuple = ()
    measurement: dict | None = None   # {'value','unit','required_for_completion'}
    infer_single_target: bool = False  # 只绑定了一个目标时，用它补出观察缺失的位置
    evidence_sources: tuple = ()       # 非空时只有这些状态（如 'manual'）能确认完成
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    label: int | None = None

    @property
    def needs_explicit(self):
        """是否有「明说才成立」的完成要求：要看完成标志、位置覆盖或次数时，默认为不算完成。"""
        return bool(self.requires_completion or self.coverage_targets or self.required_units)


@dataclass(frozen=True)
class Plan:
    """一次判定使用的计划快照：步骤集合加顺序、数量等整体规则。

    name: 展示名。
    steps: Step 元组，按预期顺序排列。
    order_mode: 'dependencies' 只按前置依赖判定；'strict' 还要求整体出现顺序与 steps 一致。
    allow_repeats: False 时同一步骤同一目标重复出现会报 repeated_step。
    max_tolerated_gap_s: 未观测间隙的容忍上限（秒）；None 表示任何间隙都需复核，具体取值由工艺配置决定。
    strict_vocabulary: True 时，可信但计划里没有的动作标签转复核。
    has_requirements: 是否考核完成要求；False 时只看步骤是否出现，不看是否完成。
    recipe_id / recipe_version / binding_id / binding_version: 计划来源版本，随结果一起返回便于追溯。
    sources: 允许的证据来源（工位／录像 id）。
    """

    name: str
    steps: tuple
    order_mode: str = 'dependencies'
    allow_repeats: bool = True
    max_tolerated_gap_s: float | None = None
    strict_vocabulary: bool = False   # True：可信但未定义的动作标签需要复核
    has_requirements: bool = True
    recipe_id: str | None = None
    recipe_version: int | None = None
    binding_id: str | None = None
    binding_version: int | None = None
    sources: tuple = ()

    def step(self, key):
        """按 key 取步骤（不存在时抛 StopIteration）。"""
        return next(s for s in self.steps if s.key == key)


@dataclass(frozen=True)
class Observation:
    """一条观察：某来源在 [start_s, end_s] 看到的一个动作及其完成信息。

    source: 证据来源 id，必须与 evaluate 的 source 相同才会被采纳。
    action: 动作名；None 表示这一段什么都没识别出来（无手、未知动作、预热中）。
    subject / target: 对象与物理目标；target 为 None 时用 target_options 表达「其中之一」。
    trusted: 不可信的观察只作候选，永不作为完成证据。
    idle: 可信但无工序动作的背景证据。
    status: 证据来源等级（如 manual／device／candidate），受 Step.evidence_sources 约束。
    completed: True／False／None（None 表示没看清）；units 是本次观察内明确完成的累计数。
    confidence / provider / measurement / label / id: 追溯与展示用的附属信息。
    """

    source: str
    start_s: float
    end_s: float
    action: str | None             # None：没识别出东西（无手、未知、预热中）
    subject: str | None = None
    target: str | None = None
    trusted: bool = True           # 不可信观察永远不作为完成证据
    idle: bool = False             # 可信的背景证据
    status: str = 'manual'
    confidence: float | None = None
    completed: bool | None = None
    units: int | None = None       # 本次观察内明确看到的累计数量
    provider: str = ''
    measurement: dict | None = None
    label: int | None = None
    id: str | None = None
    # 位置未知时动作可能出现的候选目标（例如「两个接头之一」）；候选不算位置覆盖。
    target_options: tuple = ()


@dataclass
class Occurrence:
    """判定内部结构：同一动作、同一目标、时间上重叠或相接的观察合并成的一次「发生」。

    step: 归属的步骤；None 表示没匹配上或没确定归属。
    completed / units / measurement: 合并后的完成状态、数量与测量值；来源冲突时为 None。
    observations: 参与合并的观察；conflicts: 合并时发现的冲突说明。
    clipped: 是否被本轮时间窗截断（截断后不再采信完成与数量）。
    validity: 'valid' 有效；'wrong_order' 顺序异常；'uncertain_prerequisite' 前置证据不足需复核。
    reasons: 逐条可读的判定原因。
    decision: 最终处理方式（accepted／extra／duplicate／rework／wrong_order／review 等）。
    target_options: 未确定具体目标时的候选目标，不作为位置覆盖。
    """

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
    validity: str = 'valid'        # valid（有效）｜wrong_order（顺序异常）｜uncertain_prerequisite（前置证据不足）
    reasons: list = field(default_factory=list)
    decision: str = ''
    target_options: tuple = ()


def validate_plan(plan):
    """检查计划是否自洽，返回可读问题列表；空列表表示可以用于判定。

    检查范围：顺序模式与容忍间隙的取值、步骤 key 唯一、动作非空、目标不重复且覆盖目标属于可操作目标、
    次数为正整数、前置条件合法（scope、父步骤存在、对应位置前置必须唯一覆盖本步骤的目标且不会被忽略）、
    同动作同对象的多个实例目标不重叠（否则证据无法归属），以及前置关系无环。
    返回：去重后的字符串列表；有内容时 evaluate 会直接抛 ValueError，不会带病判定。
    """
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
                # 一个不覆盖本步骤任何目标的父步骤在判定时会被静默跳过，前置就形同不设
                # （例如蘸漆这类次数步骤）；这里直接拒绝，避免出错无声。
                for parent in p.parents:
                    if not set(lookup[parent].coverage_targets) & set(s.targets):
                        errors.append(f'{s.key} 的对应位置前置 {parent} 不覆盖本实例的任何目标，前置会被忽略；请改用全部完成在前')
    # 一条观察最多只能归属一个步骤：同动作同对象的多个实例只能在目标互不重叠时并存。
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
        """深度优先遍历以 key 为起点的前置链，发现环路就记一条问题（visiting 是递归栈，done 是已确认过）。"""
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
    """把一条观察裁到本轮时间窗 [start_s, end_s] 内。

    返回：(裁剪后的观察, 是否被裁剪)。被裁剪意味着这段动作没有看到全貌，因此清掉 completed 与 units，
    不拿残段去证明完成或数量。用 replace 生成新对象，不改原观察。
    """
    clipped = observation.start_s < start_s - EPS or observation.end_s > end_s + EPS
    result = replace(observation, start_s=max(start_s, observation.start_s), end_s=min(end_s, observation.end_s))
    if clipped:
        # 只看到一部分的动作无法证明完成，也无法证明数量。
        result = replace(result, completed=None, units=None)
    return result, clipped


def _union(intervals):
    """区间并集：合并重叠或首尾相接（容差 EPS）的 [start, end]，返回按起点排序的区间列表。"""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1] + EPS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _subtract(start, end, covered):
    """区间差集：[start, end] 减去 covered 覆盖的部分，返回剩下的片段列表。

    covered 需是已合并、按起点排序的区间（见 _union）。用于从一轮时间窗里抠出已观测段，
    剩下的才是需要复核或可容忍的未观测段。
    """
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
    """合并多条证据对同一个值的结论。

    只统计非 None 的取值：全一致（或只有一个）就返回它；出现多个不同取值说明来源互相矛盾，
    往 conflicts 追加说明并返回 None（无法采信，交给上层转复核）。
    """
    known = {v for v in values if v is not None}
    if len(known) > 1:
        conflicts.append(f'不同证据来源对{name}结论不一致')
        return None
    return next(iter(known), None)


def _build_occurrences(observations, clipped_ids):
    """把同一动作、同一目标、时间上重叠的观察合并成一次「发生」。

    合并规则（关键约束）：重叠说明两个来源（或两段切分）看到的是同一个物理动作，合成一次；
    首尾恰好相接的两段，只有当双方都没有声称完成时才合并（对齐分段器把一段动作切开的常见情形）；
    片段之间的未知／空闲时间属于边界，绝不跨过它合并。
    observations: 已归属步骤的观察（或至少已确定动作与目标）；clipped_ids: 被时间窗裁剪过的观察 id 集合。
    返回：Occurrence 列表；合并后的完成状态、数量、测量值由 _merge_values 统一，冲突记进 conflicts。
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


# 处理结果的中文说明，随每条观察一起返回给页面／记录。
_DECISION_TEXT = {
    'accepted': '已采纳为完成证据', 'extra': '该实例要求已满足；额外动作保留，不扩充完成要求',
    'duplicate': '与同一次动作的其他证据合并，不重复计数', 'rework': '未满足前置的早期操作，已被后续返工取代',
    'wrong_order': '开始前未完成前置步骤', 'review': '证据不足，需复核', 'unmatched': '没有匹配的工序实例或目标绑定',
    'unbound_target': '目标不在本工位绑定内',
}


def compile_recipe(recipe, binding, atoms):
    """把工艺（动作库 → 实例 → 卡片）与独立的工位绑定编译成计划快照。

    recipe: 已发布工艺；binding: 该工位的绑定（提供目标角色到物理目标的映射）；
    atoms: 动作库，只用来取动作显示名。
    完成条件的编译：requirement.type 为 'coverage' 编译成 coverage_targets，
    为 'count' 编译成 required_units；测量要求仅在给了 measurement 时生效。
    异常：recipe_errors 有内容时抛 ValueError（不编译出有问题的计划）。
    返回：Plan，带工艺与绑定的 id／版本，供结果追溯。
    """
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
    """检查工艺与工位绑定能否配合使用，返回可读问题列表（空列表表示可用）。

    检查范围：schemaVersion、工艺／绑定标识与版本、绑定是否属于该工艺、卡片与检查项 id 唯一、
    动作在动作库中、目标角色在工艺里声明且在绑定里映射到物理目标、对象／完成条件完整、
    次数为正整数、标准耗时要么留空要么为正数（具体业务取值由工艺配置决定）、前置条件合法；
    最后用一份等价 Plan 再过一遍 validate_plan。
    v3 工艺／v2 绑定附带的识别配置由 edge.core.recognition.engine 校验，这里不重复。
    返回：去重后的字符串列表。
    """
    errors = []
    # v3 工艺／v2 绑定额外带识别配置，那部分由 edge.core.recognition.engine 校验。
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
