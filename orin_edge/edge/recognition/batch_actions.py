"""整批识别：一批油箱从上台到搬走，把逐帧检测变成判定内核能用的观察，并给出这一批的起止。

职责：把油箱摞跟踪（stacks）、工具动作（tool_actions）、工序对应（work_steps）串成一条链路；
实时运行与离线回放评测都走这里，保证两边结论一致。
输入输出：入参是 [(时刻, 检测列表)] 与工具配置（工位绑定的 toolActions 段）；出参是观察列表、作业段与批次起止。
检测列表每项为 (类别名, 置信度, 框)；类别名只在配置里出现。
边界：不加载模型、不判断是否合格。逐帧推进，一批再长，每次也只处理新来的画面。
"""
from edge.recognition.sights import grade
from edge.recognition.stacks import BREAK_S, StackTracker
from edge.recognition.tool_actions import ToolActions
from edge.recognition.work_steps import assign_checks, marker_times, observations, unsure_spans

EPS = 1e-6
ACTIVE_S = 1e-3   # 正在进行的作业，结束时刻记在“现在”之后这么一点，内核据此当作未结束


def split_detections(detections, config):
    """把一帧检测按配置拆成 (油箱框列表, {工具: 框列表}, {工具: 辅助物框列表})。"""
    tanks = [(box, confidence) for name, confidence, box in detections if name in config['stack']['classes']]
    pick = lambda spec, key: [box for name, confidence, box in detections   # noqa: E731
                              if name in spec.get(key, []) and confidence >= spec.get('minConfidence', 0.35)]
    return (tanks, {tool: pick(spec, 'classes') for tool, spec in config['tools'].items()},
            {tool: pick(spec, 'supportClasses') for tool, spec in config['tools'].items()})


class BatchRun:
    """一段连续画面的识别状态：逐帧喂入，随时可取当前结果；同样的画面一次喂完或分多次喂，结果相同。

    events / history / unseen: 批次事件、[(t, 各摞)]、疑似时段；markers: {标志名: [看到的时刻]}；
    sights: {(工具, 摞 id): [逐帧所见]}，按时间排好，挑关键帧用（见 recognition/sights.py）。
    """

    def __init__(self, config):
        self.config = config
        self.tracker = StackTracker(config['stack'].get('settings'), config['stack'].get('expected'))
        tools = {name: {k: v for k, v in spec.items() if k not in ('classes', 'supportClasses', 'minConfidence')}
                 for name, spec in config['tools'].items()}
        self.actions = ToolActions(tools, config['frameWidth'], config.get('settings'))
        self.events, self.history, self.done, self.last = [], [], [], None
        self.markers = {name: [] for name in config.get('markers', {})}
        self.sights, self.recent = {}, {}   # recent: {t: (各摞, 检测列表)}，等工具动作定论后配上位置与可信度

    @property
    def unseen(self):
        """“工具在手但没看清”的时段。"""
        return self.actions.unseen

    def feed(self, frames):
        """喂入 [(t, 检测列表)]，时间递增。"""
        for t, detections in frames:
            tanks, boxes, support = split_detections(detections, self.config)
            self.events += self.tracker.update(t, tanks)
            stacks = self.tracker.current()
            self.history.append((t, stacks))
            self.recent[t] = (stacks, detections)
            self.done += self.actions.update(t, boxes, stacks, support)
            self.collect_sights(t)
            for name, spec in self.config.get('markers', {}).items():
                if any(k in spec['classes'] and c >= spec['minConfidence'] for k, c, _ in detections):
                    self.markers[name].append(t)
            self.last = t

    def collect_sights(self, now, final=False):
        """取走工具动作刚定论的逐帧所见，评好级别存下；已经定论的画面不再留底。"""
        for sight in grade(self.actions.sights, self.recent, self.config):
            self.sights.setdefault((sight['tool'], sight['stack']), []).append(sight)
        self.actions.sights.clear()
        wait = max((tool['wait'] for tool in self.actions.tools.values()), default=0.0)
        for t in [t for t in self.recent if final or now - t >= wait]:
            del self.recent[t]

    def segments(self, final):
        """作业段，按开始时间排好。final=False 表示后面还有画面：不足以下结论的几秒先不算，

        正在进行的段带 open=True，且不改变状态；final=True 结束所有未完的段，之后不能再喂。
        """
        if final:
            self.done += self.actions.flush()
            self.collect_sights(self.last, final=True)
        return sorted(self.done + ([] if final else self.actions.ongoing()), key=lambda s: s['start_s'])


def batch_span(events):
    """事件里第一批的 (开始, 结束)；还没开始为 (None, None)，还没结束时结束为 None。"""
    start = next((e['t'] for e in events if e['type'] == 'batch_started'), None)
    return start, next((e['t'] for e in events if e['type'] == 'batch_ended'), None)


def watched_spans(history):
    """看得见台面的时段 [[起, 止], …]：至少有一摞看得到；断开超过 BREAK_S 就另起一段。

    所有摞同时看不到（取流中断、镜头被挡）的时段不算看过，内核不会把它当成“没做”的依据。
    """
    spans = []
    for t, stacks in history:
        if not any(s['visible'] for s in stacks):
            continue
        if spans and t - spans[-1][1] <= BREAK_S:
            spans[-1][1] = t
        else:
            spans.append([t, t])
    return spans


def stack_targets(events, history, targets):
    """各摞编号 → 物理目标：最先出现的几摞，按它们第一次同时在台上时从上到下对应 targets。

    不能只按出现先后：识别中途启动时，被人挡住的那一摞会晚出现。被并走的编号跟着并入的那一摞。
    """
    merged = {e['stack']: e['into'] for e in events if e['type'] == 'stack_merged'}
    ids = [i for i in dict.fromkeys(e['stack'] for e in events if e['type'] == 'stack_added') if i not in merged]
    ids = ids[:len(targets)]
    together = next((present for _, stacks in history if set(ids) <= set(present := [s['id'] for s in stacks])), ids)
    found = dict(zip([i for i in together if i in ids], targets))
    for stack, into in reversed(merged.items()):
        if into in found:
            found[stack] = found[into]
    return found


def recognised_checks(config):
    """配置里能识别的检查项 id 集合。"""
    return {c for rule in config['checks'].values() for c in ([rule] if isinstance(rule, str) else
            [*rule['rounds'], *rule.get('whenSeen', {}).values()])}


def tools_of_check(config, check):
    """哪些工具的作业会归到这个检查项。"""
    return [tool for tool, rule in config['checks'].items()
            if check in recognised_checks({'checks': {tool: rule}})]


def recognise(run, checks, source, trusted=(), final=True):
    """把一批的识别状态变成观察，返回 {'observations', 'segments', 'span', 'watched', 'targets'}。

    run: 已喂入画面的 BatchRun；checks: {检查项 id: 工艺里的检查项}；source: 视频源 id；
    trusted: 可当完成证据的检查项（developmentTrust）；final: 见 BatchRun.segments。返回里的 targets 是 {摞 id: 目标}。
    摞与 config['targets'] 的对应见 stack_targets。
    """
    config = run.config
    targets = stack_targets(run.events, run.history, config['targets'])
    markers = {name: seen for name, times in run.markers.items() if (seen := marker_times(times)) is not None}
    segments = [{**s, 'end_s': run.last + ACTIVE_S} if s.get('open') else s for s in run.segments(final)]
    assigned = assign_checks(segments, config['checks'], markers)
    watched, span = watched_spans(run.history), batch_span(run.events)
    if watched and span[0] is not None and 0 < watched[0][0] - span[0] <= BREAK_S:
        watched[0][0] = span[0]     # 立项要确认一会儿，但油箱从 span[0] 起就看得到
    found = observations(assigned, checks, targets, source, watched,
                         unsure_spans(run.unseen, assigned, targets), trusted)
    return {'observations': found, 'segments': segments, 'span': span, 'watched': watched, 'targets': targets}


def config_errors(config, recipe, binding):
    """检查绑定的 toolActions 段与工艺、绑定是否对得上，返回问题清单。"""
    checks = {c['id'] for card in recipe['cards'] for c in card['checks']}
    targets = {t for ts in binding.get('roles', {}).values() for t in ts}
    found = []
    if config.get('model') not in binding.get('models', {}):
        found.append(f'toolActions.model {config.get("model")} 不是工位绑定里的模型')
    unknown = sorted(recognised_checks(config) - checks)
    if unknown:
        found.append(f'toolActions.checks 含工艺中不存在的检查项：{unknown}')
    missing = [t for t in config['targets'] if t not in targets]
    if missing:
        found.append(f'toolActions.targets 含绑定中不存在的目标：{missing}')
    return found


class BatchObserver:
    """给 CycleTracker 用的观察器：从缓冲的画面事实得到观察，并说明这一批何时开始、何时结束。

    按批切分：台面上出现油箱摞即开始，全部搬走即结束，中途人离开或工序做完都不结束。
    recipe / binding: 已发布的工艺与绑定（绑定含 toolActions 段）；source_id: 视频源 id；
    trusted: 开发期放行的检查项。异常：配置对不上时抛 ValueError。
    """

    def __init__(self, recipe, binding, source_id, trusted=()):
        self.config, self.source_id, self.trusted = binding['toolActions'], source_id, trusted
        problems = config_errors(self.config, recipe, binding)
        if problems:
            raise ValueError('；'.join(problems))
        self.checks = {c['id']: c for card in recipe['cards'] for c in card['checks']}
        self.run, self.start, self.targets = None, None, {}

    def advance(self, facts, start_s, end_s):
        """把 [start_s, end_s] 内还没喂过的画面喂给识别，返回 BatchRun；换了起点或时间倒退就从头来。"""
        records = facts.get(self.config['model'], {})
        if self.run is None or self.start != start_s or (self.run.last is not None and self.run.last > end_s + EPS):
            self.run, self.start = BatchRun(self.config), start_s
        after = self.run.last if self.run.last is not None else start_s - 2 * EPS
        self.run.feed((t, [(p['class_name'], p['confidence'], p['bbox_xyxy']) for p in records[t]['predictions']])
                      for t in sorted(t for t in records if after + EPS < t <= end_s + EPS))
        return self.run

    def __call__(self, facts, start_s, end_s):
        """观察列表；窗口里没有画面时为空。正在进行的作业结束时刻记在 end_s 之后。"""
        run = self.advance(facts, start_s, end_s)
        if run.last is None:
            return []
        found = recognise(run, self.checks, self.source_id, self.trusted, final=False)
        self.targets = found['targets']
        return found['observations']

    def sights(self, check=None, target=None):
        """这一批到目前为止的逐帧所见，按 (工具, 摞) 分组：[[所见…], …]；给了检查项和目标就只取相关的组。"""
        if self.run is None:
            return []
        tools = None if check is None else tools_of_check(self.config, check)
        return [group for (tool, stack), group in self.run.sights.items()
                if tools is None or (tool in tools and self.targets.get(stack) == target)]

    def span(self, facts, start_s, end_s):
        """窗口内第一批的 (开始, 结束)，没有则为 None。"""
        return batch_span(self.advance(facts, start_s, end_s).events)
