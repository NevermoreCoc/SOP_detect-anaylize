"""Plain-language step facts for the board: what a step requires, how far it got and why it is (not) done.

Everything is read from a sop_kernel evaluation (requirements, step_status,
issues) and the recipe/binding; nothing here decides completion. The field
state is the shop-floor view of the kernel's: 待执行 todo, 进行中 active,
已完成 done, 未完成 failed, 需确认 confirm — candidate-level evidence is not a
state an operator can act on, so it stays "todo" with the reason saying so.
"""
FIELD_STATES = ('todo', 'active', 'done', 'failed', 'confirm')


class Names:
    def __init__(self, recipe, binding, atoms, subjects):
        self.recipe, self.binding, self.atoms, self.subjects = recipe, binding, atoms, subjects
        self.checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}

    def target(self, t):
        return self.binding.get('targetNames', {}).get(t, t)

    def title(self, check_id):
        return self.checks.get(check_id, {}).get('title', check_id)

    def need(self, check, target=None):
        """What the step requires, as one sentence (mirrors the editor's step sentence)."""
        atom = self.atoms.get(check['atom'], {})
        verb, unit = atom.get('name', check['atom']), atom.get('unit', '次')
        targets = [target] if target else self.binding['roles'].get(check['targets'], [])
        names = [self.target(t) for t in targets]
        if check['requirement']['type'] == 'count':
            what = f"累计做够 {check['requirement']['count']} {unit}「{verb}」"
        elif len(names) > 1:
            what = f"对 {'、'.join(names)} 各做一次「{verb}」"
        else:
            what = f"对 {names[0] if names else '（未指定位置）'} 做「{verb}」"
        deps = [f"{'、'.join('「' + self.title(f) + '」' for f in d['from'])}{'在同一位置' if d['scope'] == 'same_target' else ''}完成后"
                for d in check.get('requires', [])]
        subject = self.subjects.get(check['subject'], check['subject'])
        return f"{'，'.join(deps) + '，' if deps else ''}用{subject}{what}"


def progress(check, requirement, target=None):
    """(done, total) of a step: positions covered or units counted; None when the kernel gave no requirement."""
    if requirement is None:
        return None
    if requirement.get('required_units'):
        return min(requirement.get('observed_units') or 0, requirement['required_units']), requirement['required_units']
    required = [target] if target else requirement.get('required_targets') or []
    seen = set(requirement.get('observed_targets') or [])
    return sum(t in seen for t in required), len(required)


def step_issue(issues, check_id, target):
    return [i for i in issues if i.get('label') == check_id
            and (target is None or i.get('target_id') in (None, target))]


def describe(node, check, evaluation, names, display_state=None, closed=False):
    """{field, progress, need, reason} of one node (a check, or one target of it)."""
    key, target = node['check'], node.get('target')
    status = evaluation['step_status'][key]
    requirement = next((r for r in evaluation['requirements'] if r['label'] == key), None)
    done, total = progress(check, requirement, target) or (None, None)
    issues = step_issue(evaluation['issues'], key, target)
    # While the cycle runs, "missing" and "not all done yet" are just not finished; at the end they are failures.
    pending = {'missing_step', 'incomplete_requirement'} if not closed else {'missing_step'}
    definite = [i for i in issues if i['type'] not in pending]
    complete = (done == total and total) if target else status['status'] == 'complete'
    manual = 'manual' in check.get('evidenceSources', ())
    if definite:
        field, reason = 'failed', definite[0].get('message') or '与工艺要求不符'
    elif complete:
        field, reason = 'done', '已完成'
    elif display_state == 'active':
        field, reason = 'active', '正在进行'
    elif status['status'] == 'review':
        field = 'confirm'
        reason = '；'.join(status['reasons']) or '证据需要复核才能确认'
    elif manual:
        field, reason = 'confirm', '这一步只认人工确认，等待确认'
    elif status['status'] == 'partial' and requirement:
        missing = [names.target(t) for t in (requirement.get('required_targets') or [])
                   if t not in set(requirement.get('observed_targets') or [])]
        field = 'failed' if closed else 'todo'
        reason = f"做了一部分，还缺 {'、'.join(missing)}" if missing else '做了一部分，次数还不够'
    elif closed and status['status'] == 'unknown':
        seen = f"只看到候选级的疑似动作 {status['candidates']} 次；" if status.get('candidates') else ''
        field, reason = 'confirm', seen + '画面里有看不到的时段，无法确认这一步是否做过'
    elif closed:
        field = 'failed'
        reason = (f"只看到候选级的疑似动作 {status['candidates']} 次，本轮不能确认完成" if status.get('candidates')
                  else '本轮结束时没有观察到这一步')
    elif status.get('candidates'):
        field = 'todo'
        reason = f"看到疑似动作 {status['candidates']} 次，但识别证据还是候选级，不能确认完成"
    else:
        waiting = [names.title(f) for d in check.get('requires', []) for f in d['from']
                   if evaluation['step_status'].get(f, {}).get('status') != 'complete']
        field = 'todo'
        reason = f"等待前置步骤「{'」「'.join(dict.fromkeys(waiting))}」完成" if waiting else '尚未观察到'
    return {'field': field, 'progress': [done, total] if total else None,
            'need': names.need(check, target), 'reason': reason}
