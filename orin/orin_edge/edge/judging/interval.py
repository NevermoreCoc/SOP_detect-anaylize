"""观察裁剪、区间集合运算与「发生」合并。"""
from __future__ import annotations

from dataclasses import replace

from edge.judging.models import EPS, Occurrence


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
