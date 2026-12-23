"""测试用的合成事件流：按已发布工艺生成一条完整观测的轮次输入。

这些只是测试输入（不是模型输出，也不是实测时长），内核像对待任何观察一样判定它们；
生产代码里没有演示数据生成器。
依赖 config/pushed/published 下已发布的工艺与绑定（检查项、目标角色、依赖关系），不合规时直接报错。
边界：只造数据、不复刻判定规则；idle 证据填满空档，使"没做"等于"缺失"。
"""
import edge.tools.config
from edge.judging.kernel import recipe_errors

CASES = ('normal', 'missing', 'early', 'repeat', 'rework', 'unknown')


def _checks(recipe):
    """把工艺各卡片下的检查项摊平成一个列表。"""
    return [c for card in recipe['cards'] for c in card['checks']]


def fixture(recipe, binding, case='normal'):
    """生成一条合成、完整观测的事件流（不是模型输出）；这里不复刻任何判定规则。

    recipe／binding 要先过 recipe_errors 校验，case 取 CASES 之一（缺失、早做、重复、返工、未知等），
    由它裁剪或改写事件，让不同缺陷场景都能用同一份工艺造出来。
    校验不通过或 case 非法时抛 ValueError；依赖有环时同样报错。
    """
    errors = recipe_errors(recipe, binding, edge.tools.config.load_library()['atoms'])
    if errors:
        raise ValueError('；'.join(errors))
    if case not in CASES:
        raise ValueError(f'case 必须是 {CASES} 之一')
    source = binding['sources'][0]['id']
    checks = _checks(recipe)
    pending = []
    for c in checks:
        targets = binding['roles'][c['targets']]
        for target in targets if c['requirement']['type'] == 'coverage' else targets[:1]:
            pending.append((c, target))
    order = []
    while pending:
        # 任意一种满足已声明前置的顺序即可；这里只用来给夹具排序。
        index = next((i for i, (c, t) in enumerate(pending) if all(
            not any(q[0]['id'] in dep['from'] and (dep['scope'] == 'all' or q[1] == t) for q in pending)
            for dep in c.get('requires', []))), None)
        if index is None:
            raise ValueError('无法生成测试事件：依赖存在环路')
        order.append(pending.pop(index))
    observations, t = [], 2.0
    for n, (c, target) in enumerate(order, 1):
        units = c['requirement'].get('count') if c['requirement']['type'] == 'count' else None
        measurement = c.get('measurement')
        observations.append({
            'id': f'event-{n}', 'source': source, 'start_s': t, 'end_s': t + 1, 'action': c['atom'],
            'subject': c['subject'], 'target': target, 'completed': True, 'units': units, 'provider': '演示输入',
            'status': 'manual', 'fixtureCheckId': c['id'],
            **({'measurement': {'verification': 'manual', 'value': measurement['value']}} if measurement else {})})
        t += 2
    marks = [o for o in observations if o['action'] == 'surface.mark']
    if case == 'repeat' and len(marks) > 1:
        marks[-1]['target'] = marks[0]['target']
    elif case == 'unknown' and marks:
        marks[-1].update(target=None, trusted=False, status='predicted', provider='模型候选', completed=None)
    elif case == 'missing':
        dependent = next((c for c in checks if c['atom'] == 'surface.mark' and c.get('requires')), None) or next(
            (c for c in checks if c.get('requires')), None)
        if dependent:
            missing_id = dependent['requires'][0]['from'][0]
            observations = [o for o in observations if o['fixtureCheckId'] != missing_id]
    elif case == 'early' and marks:
        marks[0].update(start_s=0.2, end_s=0.7)
    elif case == 'rework' and marks:
        observations.append({**marks[0], 'id': 'event-early', 'start_s': 0.2, 'end_s': 0.7})
    end = t + 1
    # idle 证据填满每个空档，夹具才是完整观测的，缺席即"没做"；它不与动作或候选重叠。
    cursor = 0.0
    for n, o in enumerate(sorted(observations, key=lambda o: o['start_s'])):
        if o['start_s'] > cursor:
            observations.append({'id': f'idle-{n}', 'source': source, 'start_s': cursor, 'end_s': o['start_s'],
                                 'action': None, 'idle': True, 'provider': '演示输入', 'status': 'manual'})
        cursor = max(cursor, o['end_s'])
    observations.append({'id': 'idle-end', 'source': source, 'start_s': cursor, 'end_s': end, 'action': None,
                         'idle': True, 'provider': '演示输入', 'status': 'manual'})
    observations.sort(key=lambda o: (o['end_s'], o['start_s']))
    return {'run': {'source': source, 'start_s': 0, 'end_s': end, 'kind': 'simulation'}, 'observations': observations}
