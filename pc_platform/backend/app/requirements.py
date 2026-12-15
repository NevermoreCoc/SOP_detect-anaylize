"""Completion and prerequisite checks for SOPs with interchangeable steps.

Counts are explicit cumulative observations, never inferred from clip counts.
Judgment itself lives in sop_kernel; this module validates the legacy config.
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
        sources = step.get('evidence_sources', [])
        if not isinstance(sources, list) or any(v not in ('manual', 'rule', 'predicted') for v in sources):
            raise ValueError('evidence_sources 只能列出 manual、rule、predicted')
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


def check_requirements(events, config, start_s, end_s):
    """Return findings, uncertain evidence, and per-step completion state.

    Thin wrapper over the shared kernel for callers that judge a sub-flow from
    already accepted events (e.g. the step-6 manual reference check).
    """
    from app.kernel import Observation, compile_legacy, evaluate
    plan = compile_legacy({'name': config.get('name', ''), 'order_mode': 'dependencies', 'allow_repeats': True,
                           **config, 'steps': [{'requires_completion': False, **s} for s in config['steps']]})
    source = '__requirements__'
    observations = [Observation(source, e.start_s, e.end_s, None if e.label is None else f'label:{e.label}',
                                target=e.target_id, completed=e.completed, units=e.completed_units,
                                status=e.status, label=e.label) for e in events]
    # The accepted events are taken as the whole truth of this window: time
    # between them is idle, so a missing prerequisite is an order error here.
    covered = sorted((e.start_s, e.end_s) for e in events)
    cursor = start_s
    for a, b in covered + [(end_s, end_s)]:
        if a > cursor:
            observations.append(Observation(source, cursor, a, None, idle=True))
        cursor = max(cursor, b)
    result = evaluate(plan, observations, source, start_s, end_s)
    uncertain = result['uncertain_intervals']
    issues = [i for i in result['issues'] if i['type'] != 'missing_step']
    return issues, uncertain, result['requirements']
