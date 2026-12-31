"""计划自洽性校验：顺序、目标、次数、前置与无环检查。"""
from __future__ import annotations

import math

from edge.judging.models import SCOPES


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
