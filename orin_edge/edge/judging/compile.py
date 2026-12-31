"""工艺与工位绑定编译成计划快照，以及编译前校验。"""
from __future__ import annotations

from edge.judging.models import SCOPES, Plan, Prerequisite, Step
from edge.judging.validate import validate_plan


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
                binding_version=binding['version'], sources=tuple(s['id'] for s in binding.get('sources', [])),
                unrecognised=tuple(recipe.get('unrecognised', ())))


def recipe_errors(recipe, binding, atoms):
    """检查工艺与工位绑定能否配合使用，返回可读问题列表（空列表表示可用）。

    检查范围：schemaVersion、工艺／绑定标识与版本、绑定是否属于该工艺、卡片与检查项 id 唯一、
    动作在动作库中、目标角色在工艺里声明且在绑定里映射到物理目标、对象／完成条件完整、
    次数为正整数、标准耗时要么留空要么为正数（具体业务取值由工艺配置决定）、前置条件合法；
    最后用一份等价 Plan 再过一遍 validate_plan。
    v3 工艺／v2 绑定附带的识别配置由 edge.recognition.engine 校验，这里不重复。
    返回：去重后的字符串列表。
    """
    errors = []
    # v3 工艺／v2 绑定额外带识别配置，那部分由 edge.recognition.engine 校验。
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
