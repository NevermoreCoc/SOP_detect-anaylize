"""Completion and prerequisite checks for SOPs with interchangeable steps.

Counts are explicit cumulative observations, never inferred from clip counts.
Target identities refer to the same physical location even when the part rotates.
"""


def validate_requirements(config):
    mode = config.get('order_mode', 'strict')
    if mode not in ('strict', 'dependencies'):
        raise ValueError('order_mode 必须为 strict 或 dependencies')
    steps = {step['label']: step for step in config['steps']}
    for label, step in steps.items():
        targets = step.get('required_targets', [])
        if (not isinstance(targets, list) or any(not isinstance(t, str) or not t.strip() for t in targets)
                or len(set(targets)) != len(targets)):
            raise ValueError('required_targets 必须为不重复的非空位置标识列表')
        units = step.get('required_units')
        if units is not None and (type(units) is not int or units < 1):
            raise ValueError('required_units 必须为正整数')
        if type(step.get('requires_completion', False)) is not bool:
            raise ValueError('requires_completion 必须为布尔值')
        prerequisites = step.get('prerequisites', [])
        if not isinstance(prerequisites, list):
            raise ValueError('prerequisites 必须为列表')
        for requirement in prerequisites:
            if not isinstance(requirement, dict):
                raise ValueError('前置条件必须包含 label 与 scope')
            if type(requirement.get('label')) is not int or requirement['label'] not in steps:
                raise ValueError('前置条件引用了未定义步骤')
            if requirement.get('scope', 'all') not in ('all', 'same_target'):
                raise ValueError('前置条件 scope 必须为 all 或 same_target')
            if requirement.get('scope') == 'same_target':
                parent_targets = steps[requirement['label']].get('required_targets', [])
                if not targets or not set(targets).issubset(parent_targets):
                    raise ValueError('same_target 前置条件必须覆盖本步骤的全部位置')
    visiting, done = set(), set()

    def visit(label):
        if label in visiting:
            raise ValueError('前置条件存在循环依赖')
        if label in done:
            return
        visiting.add(label)
        for requirement in steps[label].get('prerequisites', []):
            visit(requirement['label'])
        visiting.remove(label)
        done.add(label)

    for label in steps:
        visit(label)


def complete_events(events, step):
    needs_explicit = step.get('requires_completion') or step.get('required_targets') or step.get('required_units')
    return [event for event in events if event.label == step['label']
            and (event.completed is True or (not needs_explicit and event.completed is None))]


def requirement_state(events, step, target=None):
    matches = complete_events(events, step)
    targets = [target] if target is not None else step.get('required_targets', [])
    times = []
    if targets:
        for identity in targets:
            candidates = [event.end_s for event in matches if event.target_id == identity]
            if not candidates:
                return None
            times.append(min(candidates))
    if step.get('required_units') is not None:
        candidates = [event.end_s for event in matches
                      if event.completed_units is not None and event.completed_units >= step['required_units']
                      and (target is None or event.target_id == target)]
        if not candidates:
            return None
        times.append(min(candidates))
    if not targets and step.get('required_units') is None:
        if not matches:
            return None
        times.append(min(event.end_s for event in matches))
    return max(times)


def check_requirements(events, config, start_s, end_s):
    """Return findings, uncertain evidence, and per-step completion state."""
    issues, uncertain, results = [], [], []
    steps = {step['label']: step for step in config['steps']}
    for label, step in steps.items():
        name = config['labels'][str(label)]
        occurrences = [event for event in events if event.label == label]
        completed_at = requirement_state(events, step)
        matches = complete_events(events, step)
        observed_targets = sorted({e.target_id for e in matches if e.target_id is not None})
        observed_units = max((e.completed_units for e in matches if e.completed_units is not None), default=None)
        results.append({'label': label, 'action': name, 'completed': completed_at is not None,
                        'completed_at_s': completed_at, 'required_targets': step.get('required_targets', []),
                        'observed_targets': observed_targets, 'required_units': step.get('required_units'),
                        'observed_units': observed_units})
        if occurrences and completed_at is None:
            # A label alone does not prove completion, location coverage, or a count.
            metadata_missing = any(e.completed is None
                                   or (step.get('required_targets') and e.completed is True and e.target_id is None)
                                   or (step.get('required_units') and e.completed is True and e.completed_units is None)
                                   for e in occurrences)
            message = f'{name}：完成状态、位置覆盖或数量证据不足' if metadata_missing else f'{name}：必做项尚未全部完成'
            if metadata_missing:
                uncertain.append({'start_s': start_s, 'end_s': end_s, 'reason': message})
            else:
                issues.append({'type': 'incomplete_requirement', 'label': label, 'message': message})
        if config.get('order_mode') != 'dependencies':
            continue
        for event in occurrences:
            for prerequisite in step.get('prerequisites', []):
                parent = steps[prerequisite['label']]
                target = event.target_id if prerequisite.get('scope') == 'same_target' else None
                if prerequisite.get('scope') == 'same_target' and target is None:
                    uncertain.append({'start_s': event.start_s, 'end_s': event.end_s,
                                      'reason': f'{name}：无法按同一位置核对前置操作'})
                    continue
                earlier = [e for e in events if e.end_s <= event.start_s + 1e-6]
                if requirement_state(earlier, parent, target) is not None:
                    continue
                relevant = [e for e in earlier if e.label == parent['label']
                            and (target is None or e.target_id in (None, target))]
                if any(e.completed is None or (target is not None and e.target_id is None) for e in relevant):
                    uncertain.append({'start_s': event.start_s, 'end_s': event.end_s,
                                      'reason': f'{name}：前置操作完成证据不足'})
                else:
                    issues.append({'type': 'wrong_order', 'label': label, 'target_id': target,
                                   'start_s': event.start_s, 'end_s': event.end_s,
                                   'message': f'{name}开始前未完成前置步骤：{config["labels"][str(parent["label"])]}'})
    return issues, uncertain, results
