"""给看板的白话步骤事实：这一步要做什么、做到哪了、为什么还没（或已经）完成。

职责与位置：edge/records/judging.py 在每拍与每轮结束时调用，结果进轮记录与实时事件；
输入只有内核判定（requirements、step_status、issues）与工艺／绑定，这里不自己判完成。
展示状态是内核状态在现场口径上的翻译：待执行 todo、进行中 active、已完成 done、
未完成 failed、需确认 confirm；候选级证据不是操作工能处理的状态，所以留在 todo，
并在原因里写明“看到疑似动作，但证据还是候选级”。
边界：判据全部来自内核，这里只换措辞，不改结论、不引入新阈值。
"""
FIELD_STATES = ('todo', 'active', 'done', 'failed', 'confirm')
# 轮进行中内核也会列出这两类问题，但那只表示“还没做到”；轮结束后才算问题。
PENDING_ISSUES = frozenset({'missing_step', 'incomplete_requirement'})


class Names:
    """名称解析：把检查项、目标、主语、动作翻成人能读的中文说法。

    参数：recipe 工艺；binding 工位绑定（roles、targetNames）；atoms 动作库；subjects 主语表。
    只读配置、不改配置，供 need() 与 describe() 拼句子用。
    """

    def __init__(self, recipe, binding, atoms, subjects):
        self.recipe, self.binding, self.atoms, self.subjects = recipe, binding, atoms, subjects
        self.checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}

    def target(self, t):
        """目标位置的展示名（绑定里有 targetNames 就用它，否则用标识本身）。"""
        return self.binding.get('targetNames', {}).get(t, t)

    def title(self, check_id):
        """检查项标题；没标题就退回用 id，不编一个名字。"""
        return self.checks.get(check_id, {}).get('title', check_id)

    def need(self, check, target=None):
        """这一步要求做什么，拼成一句话（与 PC 编辑器的句式一致）。

        参数：check 检查项定义；target 只看某一个目标时的目标（覆盖类检查项用）。
        逻辑：次数类写成“累计做够 N 单位”，多目标写成“对 A、B 各做一次”，
        单目标写“对 X 做…”，再在前面补上前置条件。数量、单位都取自工艺与动作库。
        """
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
    """这一步的 (已完成, 总数)：覆盖类按位置数、次数类按次数；内核没给要求时返回 None。

    参数：check 检查项定义；requirement 内核给出的这一步要求（required_units/observed_units、
    required_targets/observed_targets）；target 只看单个目标时的目标。
    已完成数会被截到总数以内，避免“多做”显示成超额进度。
    """
    if requirement is None:
        return None
    if requirement.get('required_units'):
        return min(requirement.get('observed_units') or 0, requirement['required_units']), requirement['required_units']
    required = [target] if target else requirement.get('required_targets') or []
    seen = set(requirement.get('observed_targets') or [])
    return sum(t in seen for t in required), len(required)


def step_issue(issues, check_id, target):
    """筛出属于该检查项（及该目标）的问题；不指定目标时返回整项的问题。

    整项“没做全”没说是哪个目标，不挂到单个目标上：各目标做没做由 node_status 说明。
    """
    return [i for i in issues if i.get('label') == check_id and (target is None or i.get('target_id') == target
            or (i.get('target_id') is None and i['type'] != 'incomplete_requirement'))]


def node_status(node, evaluation):
    """节点的内核状态 {status, reasons, candidates}；节点带目标时，把整项的状态落到这个目标上。

    只换粒度，不改结论：该目标已有完成证据即 complete；证据待复核的仍是 review；其余在轮未结束时是
    waiting，轮结束后看整轮结论——内核判“无法判定”时只能算 unknown，不能说成漏做。
    """
    status, target = evaluation['step_status'][node['check']], node.get('target')
    if target is None:
        return status
    requirement = next((r for r in evaluation['requirements'] if r['label'] == node['check']), {})
    if target in (requirement.get('observed_targets') or ()):
        return {'status': 'complete', 'reasons': [], 'candidates': 0}
    if any(o['step'] == node['check'] and o['target_id'] == target and o['decision'] == 'review'
           for o in evaluation['timeline']):
        return {**status, 'status': 'review'}
    left = 'waiting' if not evaluation['closed'] else \
        'unknown' if evaluation['status'] == 'INDETERMINATE' else 'missing'
    return {'status': left, 'reasons': [], 'candidates': 0}


def describe(node, check, evaluation, names, display_state=None, closed=False):
    """给一个节点（检查项或它的某个目标）生成 {field, progress, need, reason}。

    参数：node 视图节点；check 工艺里的检查项；evaluation 内核判定；names 名称解析器；
    display_state 视图给出的展示状态（'active' 等）；closed 是否已轮结束。
    返回：field 取 FIELD_STATES 之一，progress 为 [已完成, 总数] 或 None，need 是要求说明，
    reason 是给人看的原因。
    判定顺序：确定性问题 → 已完成 → 进行中 → 需复核 → 只认人工 → 做了一部分 →
    已结束但看不到 → 已结束未做 → 有候选级证据 → 等前置。轮未结束时缺步骤只能算“还没做”，
    轮结束时才算失败——同一个内核状态在过程与结论里口径不同。
    """
    key, target = node['check'], node.get('target')
    status = node_status(node, evaluation)
    requirement = next((r for r in evaluation['requirements'] if r['label'] == key), None)
    done, total = progress(check, requirement, target) or (None, None)
    issues = step_issue(evaluation['issues'], key, target)
    # 轮还在进行时，“没看到这一步”和“还没做全”都只是没做完；轮结束时前者才算失败
    pending = PENDING_ISSUES if not closed else {'missing_step'}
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
        waiting = [names.title(f) for d in check.get('requires', []) for f in d['from'] if f in evaluation['step_status']
                   and node_status({'check': f, 'target': target if d['scope'] == 'same_target' else None},
                                   evaluation)['status'] != 'complete']
        field = 'todo'
        reason = f"等待前置步骤「{'」「'.join(dict.fromkeys(waiting))}」完成" if waiting else '尚未观察到'
    return {'field': field, 'progress': [done, total] if total else None,
            'need': names.need(check, target), 'reason': reason}
