"""一轮判定随时间变化的样子：节点、来自内核的状态，以及支撑它们的观察。

职责：把工艺检查项变成节点，按播放时间反复问内核「到此为止判定如何」，得到节点状态与原因。
输入输出：输入是工艺、工位绑定、观察列表与时间点；输出是快照／汇总 dict。
边界：这里不做任何完成判定——每个状态都来自某一次 edge.judging.kernel 的 evaluate 结果。
"""
from edge.recognition.engine import condition_objects, recognition_errors
from edge.recognition.batch_actions import recognised_checks, tools_of_check
from edge.records.explain import node_status
from edge.judging.kernel import Observation, compile_recipe, evaluate, recipe_errors

EPS = 1e-6


def observation_from_dict(d):
    """一条观察 dict（平台线格式）转成内核的 Observation；缺省字段按内核默认值处理。"""
    return Observation(
        source=d['source'], start_s=float(d['start_s']), end_s=float(d['end_s']), action=d.get('action'),
        subject=d.get('subject'), target=d.get('target'), trusted=bool(d.get('trusted', True)),
        idle=bool(d.get('idle', False)), status=d.get('status', 'manual'), confidence=d.get('confidence'),
        completed=d.get('completed'), units=d.get('units'), provider=d.get('provider', ''),
        measurement=d.get('measurement'), id=d.get('id'), label=d.get('label'),
        target_options=tuple(d.get('targetOptions') or ()))


def tool_checks(binding):
    """由工具动作识别的检查项（绑定的 toolActions 段）；没有这一段时为空集。"""
    return recognised_checks(binding['toolActions']) if binding.get('toolActions') else set()


def tool_objects(binding, check):
    """工具动作类检查项要在画面上框出的对象：油箱摞与所用工具（按绑定里的类别名对应）。"""
    config = binding.get('toolActions')
    if not config or check not in recognised_checks(config):
        return []
    classes = set(config['stack']['classes']).union(*(config['tools'][t]['classes'] for t in tools_of_check(config, check)))
    return [name for name, spec in binding.get('objects', {}).items() if classes & set(spec['classes'])]


def node_info(recipe, binding):
    """每个检查项用于记录的事实：名称与它绑定的对象；全部由工艺与绑定推导出来。

    返回：{检查项 id: {'check', 'name', 'objects'}}，name 取卡片编号加检查项标题。
    """
    info = {}
    for card in recipe['cards']:
        number = card['title'].split(' · ')[0]
        for c in card['checks']:
            r = c.get('recognition') or {}
            objects = list(dict.fromkeys(o for cond in r.get('frame', []) for o in condition_objects(cond)))
            objects += tool_objects(binding, c['id'])
            title = c.get('title', c['id'])
            info[c['id']] = {'check': c['id'], 'name': f'{number} {title}', 'objects': objects}
    return info


def build_run(spec, recipe, binding, atoms, observations, source=None):
    """构建一轮：计划、节点、观察及其到检查项的归属，全部由内核决定。

    spec: {'start_s','end_s','nodes': [...], 'cycleStartObserved': bool}，nodes 不给时按工艺检查项全出；
    recipe / binding / atoms: 已发布工艺、工位绑定与动作库；observations: 平台线格式的观察列表；
    source: 证据来源 id，不给则取绑定的第一个来源。
    异常：工艺／绑定校验不通过、或节点引用了不存在的检查项时抛 ValueError。
    返回：run dict（含 plan、nodes、观察、step 归属映射、结束时刻等），供 judge 反复评估。
    """
    errors = recipe_errors(recipe, binding, atoms) + recognition_errors(recipe, binding)[0]
    if errors:
        raise ValueError('；'.join(errors))
    plan = compile_recipe(recipe, binding, atoms)
    checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
    info = node_info(recipe, binding)
    unknown = [n['check'] for n in spec.get('nodes', []) if n['check'] not in checks]
    if unknown:
        raise ValueError(f'演示节点引用了工艺中不存在的检查项：{unknown}')
    target_names = binding.get('targetNames', {})
    nodes = []
    for n in spec.get('nodes') or [{'check': k} for k in checks]:
        node = {**info[n['check']], **n}
        if n.get('target') and 'name' not in n:
            node['name'] += target_names.get(n['target'], n['target'])
        nodes.append(node)
    observations = sorted((o for o in observations if spec['start_s'] <= o['start_s'] < spec['end_s']),
                          key=lambda o: (o['start_s'], o['end_s']))
    run = {'plan': plan, 'checks': checks, 'nodes': nodes, 'source': source or binding['sources'][0]['id'],
           'observations': observations, 'targetNames': target_names, 'objectNames': recipe.get('objects', {}),
           'identity': binding.get('identity', {}), 'start_s': spec['start_s'], 'end_s': spec['end_s'],
           'cycleStartObserved': spec.get('cycleStartObserved', True),
           'recognizable': {k for k, c in checks.items() if c.get('recognition')} | tool_checks(binding)}
    full = judge(run, spec['end_s'], closed=True)
    run['step'] = {e['id']: e['step'] for e in full['log'] if e.get('step')}
    # 还在进行的观察不送内核，只按识别给出的检查项挂到节点上，用来显示“进行中”
    run['step'].update({o['id']: o['check'] for o in observations
                        if o['end_s'] > spec['end_s'] + EPS and o.get('check') in checks})
    run['ends'] = sorted(o['end_s'] for o in observations)
    return run


def judge(run, t, closed=False):
    """取 t 时刻为止已结束的观察交给内核判定（closed 默认为假，表示这一轮还在进行）。

    run: build_run 的产物；t: 当前播放时间；closed: 是否按已结束的一轮来判。
    返回：内核 evaluate 的结果 dict；时间窗右端按 run 的结束时刻封顶。
    """
    finished = [observation_from_dict(o) for o in run['observations'] if o['end_s'] <= t + EPS]
    end = max(min(t, run['end_s']), run['start_s'] + 1e-3)
    return evaluate(run['plan'], finished, run['source'], run['start_s'], end, closed, run['cycleStartObserved'])


def obs_target(o):
    """一条观察的物理目标：优先取确定的目标，否则取唯一的候选目标；仍不唯一时返回 None。"""
    options = o.get('targetOptions') or []
    return o['target'] or (options[0] if len(options) == 1 else None)


def node_observations(node, run):
    """归属到某个节点的观察：检查项一致，且节点指定了目标时目标也要一致。"""
    return [o for o in run['observations'] if run['step'].get(o['id']) == node['check']
            and (node.get('target') is None or obs_target(o) == node['target'])]


def node_states(run, evaluation, t, include_active=True):
    """t 时刻每个节点的展示状态，全部来自内核这次的判定结果。

    include_active=False 时不输出「进行中」，供播放器把多个快照与观察区间自己组合。
    状态取值：active（正在做）／done（已完成）／review（有可信证据但内核仍不采纳，需复核）／
    manual（该项只认人工确认）／candidate（只有候选证据）／unsupported（没有识别配置）／idle（尚无证据）。
    有目标的节点按该目标是否已观测到来判，其余按步骤整体状态判。
    """
    states = []
    for node in run['nodes']:
        key, check = node['check'], run['checks'][node['check']]
        mine = node_observations(node, run)
        finished = [o for o in mine if o['end_s'] <= t + EPS]
        status = evaluation['step_status'][key]['status']
        if node.get('target'):
            req = next(r for r in evaluation['requirements'] if r['label'] == key)
            done = node['target'] in req['observed_targets']
        else:
            done = status == 'complete'
        if include_active and any(o['start_s'] <= t < o['end_s'] for o in mine):
            states.append('active')
        elif done:
            states.append('done')
        elif status in ('review', 'partial') and any(o['trusted'] for o in finished):
            # 内核仍无法采纳的可信证据（例如人工确认过）：把原因展示出来。
            states.append('review')
        elif 'manual' in check.get('evidenceSources', ()):
            states.append('manual')
        elif finished:
            states.append('candidate')
        elif key not in run['recognizable']:
            states.append('unsupported')
        else:
            states.append('idle')
    return states


def timeline(run):
    """每条观察结束后（且不含「进行中」）的节点状态与内核原因。

    播放器取播放时间之前最近的一个快照，并用观察区间自己标出「进行中」的节点。
    返回：[{'t', 'states', 'reasons', 'next'}]，按时间升序。
    """
    times = sorted({run['start_s']} | {o['end_s'] for o in run['observations'] if o['end_s'] <= run['end_s'] + EPS})
    snapshots = []
    for t in times:
        evaluation = judge(run, t)
        snapshots.append({'t': t, 'states': node_states(run, evaluation, t, include_active=False),
                          'reasons': [evaluation['step_status'][n['check']]['reasons'] for n in run['nodes']],
                          'next': [{'check': n['label'], 'targets': n['targets']} for n in evaluation.get('next_steps', [])]})
    return snapshots


def final_summary(run):
    """整轮按「已结束」判一次，给出每个节点的最终结果与整轮结论。

    返回：{'status', 'snapshot'（计划版本快照）, 'nodes', 'issues', 'rework', 'uncertain', 'log'}，
    nodes 每项带该节点在结束时刻的展示状态与内核步骤状态。
    """
    final = judge(run, run['end_s'], closed=True)
    return {'status': final['status'], 'snapshot': final['plan'],
            'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                       'kernelStatus': node_status(n, final)}
                      for n, s in zip(run['nodes'], node_states(run, final, run['end_s']))],
            'issues': final['issues'], 'rework': final['rework'], 'uncertain': final['uncertain_intervals'],
            'log': [{k: v for k, v in e.items()} for e in final['log']]}

