"""把一轮时间窗口交给内核判定，产出轮记录所依据的结构。

职责与位置：runtime/tracker.py 的 CycleTracker 每拍调 open_state（轮进行中）、轮结束时调 closed_judgment；
落盘由 edge/records/cycles.py 完成，这里只负责组视图并调内核。
内容与工程端回放判定一致：节点及其终态、归到节点上的观察、观察列表、状态时间线、问题清单，
外加每个节点的白话事实与应有的／实际的步骤顺序。
边界：全部结论来自 edge/records/view.py 与 edge/judging/kernel.py——本模块不判定、不改口径、
不引入第二套规则。
"""
import functools

import edge.tools.config
from edge.records.explain import Names, describe, node_status
from edge.records.view import build_run, final_summary, judge, node_observations, node_states, timeline


@functools.lru_cache(maxsize=1)
def default_subjects():
    """动作库里的主语表（“用右手”“用笔”之类）；缓存一次，避免每拍重读配置。"""
    return edge.tools.config.load_library().get('subjects', {})


def wire(o):
    """给一条观察补齐线上格式的可选字段（trusted、idle、target、targetOptions）。

    缺省值与 edge.records.view 的约定保持一致：可信、非空闲、无目标、无可选目标，
    这样实时观察与回放观察走同一套内核入口。
    """
    return {'trusted': True, 'idle': False, 'target': None, 'targetOptions': [], **o}


def cycle_view(recipe, binding, atoms, observations, source, start_s, end_s, cycle_start_observed=True,
               subjects=None):
    """把一轮的观察拼成内核视图（节点、计划、观察归属、名称表）。

    参数：recipe/binding/atoms 工艺、绑定、动作库；observations 本轮的观察；
    source 视频源 id；start_s/end_s 轮窗口（流内秒数）；cycle_start_observed 轮首是否被观测到
    （影响内核把轮首前后的证据算成返工还是待复核）；subjects 主语表，缺省读动作库；
    工艺自带的 subjects 优先（一把工具对应多道工序时，词表里没有的叫法写在工艺里）。
    返回：build_run 的视图，并挂上 names（白话名称表）。
    异常：工艺或识别配置不合法时由 build_run 抛 ValueError。
    """
    spec = {'start_s': start_s, 'end_s': end_s, 'cycleStartObserved': cycle_start_observed}
    if binding.get('toolActions'):   # 整批作业：每道工序按摞拆开，各自显示状态与关键帧
        names = binding.get('targetNames', {})
        spec['nodes'] = [{'check': c['id'], 'target': t, 'name': f"{names.get(t, t)} · {c['title']}"}
                         for card in recipe['cards'] for c in card['checks'] for t in binding['roles'][c['targets']]]
    view = build_run(spec, recipe, binding, atoms, [wire(o) for o in observations], source)
    subjects = default_subjects() if subjects is None else subjects
    view['names'] = Names(recipe, binding, atoms, {**subjects, **recipe.get('subjects', {})})
    return view


def explained(view, evaluation, states, closed):
    """逐节点生成白话事实（field/progress/need/reason），顺序与视图里的节点一一对应。"""
    return [describe(n, view['checks'][n['check']], evaluation, view['names'], s, closed)
            for n, s in zip(view['nodes'], states)]


def order(evaluation):
    """内核给出的应有步骤顺序与实际观察到的顺序（两者不同就是顺序类问题）。"""
    return {'expected': list(evaluation['expected_order']), 'observed': list(evaluation['observed_order'])}


def closed_judgment(view):
    """对已结束的窗口做终局判定，返回轮记录要用的判定结构。

    返回：{status, nodes, observations, occurrences, timeline, issues, order, unrecognised, skips}。
    其中 nodes 带每个节点的终态与归到它名下的观察 id；observations 只留记录需要的字段；
    occurrences 是内核的逐次出现明细（用于算置信度），timeline 是状态时间线；
    unrecognised 是工艺里有但还不能识别的工序名称，skips 是人工跳过了哪些、谁跳的。
    这里只用 closed=True 判一次，不做增量，保证与离线回放同结论。
    """
    summary = final_summary(view)
    evaluation = judge(view, view['end_s'], closed=True)
    facts = explained(view, evaluation, [n['state'] for n in summary['nodes']], True)
    return {
        'status': summary['status'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'final': f, 'explain': x,
                   'observations': [o['id'] for o in node_observations(n, view)]}
                  for n, f, x in zip(view['nodes'], summary['nodes'], facts)],
        'observations': [{k: o.get(k) for k in ('id', 'check', 'start_s', 'end_s', 'target', 'trusted', 'status')}
                         for o in view['observations']],
        'occurrences': evaluation['timeline'],
        'timeline': timeline(view), 'issues': summary['issues'], 'order': order(evaluation),
        'unrecognised': evaluation['plan']['unrecognised'],
        'skips': [{k: o.get(k) for k in ('check', 'target', 'units', 'by', 'note', 'start_s')}
                  for o in view['observations'] if o.get('provider') == 'manual']}


def open_state(view, t):
    """轮进行中在时刻 t 的状态快照：每个节点的展示状态、内核状态、下一步与问题。

    参数：view 由 cycle_view 生成的视图；t 当前流内时间。
    返回：{t, status, complete, completionS, nodes, next, issues, order}；
    complete 表示内核认为全部必做项已完成（轮切分据此收尾），completionS 是真正完成的时刻。
    这是看板实时展示与 cycle_started/step_done/issue 事件的数据来源，不是最终结论。
    """
    evaluation = judge(view, t, closed=False)
    states = node_states(view, evaluation, t)
    facts = explained(view, evaluation, states, False)
    return {
        't': t, 'status': evaluation['status'], 'complete': bool(evaluation['all_required_completed']),
        'completionS': evaluation['completion_time_s'],
        'nodes': [{'check': n['check'], 'target': n.get('target'), 'name': n['name'], 'state': s,
                   'kernelStatus': node_status(n, evaluation)['status'],
                   'objects': n.get('objects', []), **x}
                  for n, s, x in zip(view['nodes'], states, facts)],
        'next': [{'check': x['label'], 'targets': x['targets']} for x in evaluation.get('next_steps', [])],
        'issues': [{k: i.get(k) for k in ('type', 'label', 'target_id', 'message')} for i in evaluation['issues']],
        'order': order(evaluation)}
