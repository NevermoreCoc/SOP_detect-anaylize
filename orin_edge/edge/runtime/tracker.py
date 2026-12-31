"""轮切分与实时观察：把画面事实按节奏交给识别与内核，决定轮何时开始与结束。"""
import secrets

from edge.records.explain import PENDING_ISSUES
from edge.records.judging import closed_judgment, cycle_view, open_state
from edge.tools.settings import SETTINGS

EPS = 1e-6


def recognition_observer(recipe, binding, source_id, frame_size, development_trust=()):
    """造一个“看某段时间内缓冲画面事实”的观察器；识别只走 edge.recognition.engine。

    参数：recipe 已发布工艺；binding 工位绑定；source_id 这路视频在绑定里的源标识；
    frame_size 帧尺寸 (宽, 高)，或返回它的无参函数——实时相机在首帧到达前还不知道尺寸，
    传函数可等到真正判定时再取值；development_trust 只放行的开发期检查项。
    返回：observe(facts, start_s, end_s) -> 观察列表；窗口里没有可用帧时返回空列表。
    异常：工艺或识别配置不合法时由 engine 抛出 ValueError；尺寸始终拿不到（相机一直没出帧）
    时抛 ValueError，说明无法把归一化关键点还原成像素。
    视觉库（ultralytics 等）在函数体内按需导入，导入本模块不会拉起推理栈。
    """
    if binding.get('toolActions'):   # 整批作业按工具动作识别，不看手部
        from edge.recognition.batch_actions import BatchObserver
        return BatchObserver(recipe, binding, source_id, development_trust)
    from edge.recognition.engine import build_frames, recognize

    def observe(facts, start_s, end_s):
        size = frame_size() if callable(frame_size) else frame_size
        if size is None:
            raise ValueError('相机还没有输出任何帧，无法还原关键点的像素坐标')
        frames = build_frames(facts, binding, size, start_s, end_s + EPS)
        if not frames:
            return []
        return recognize(frames, recipe, binding, development_trust, source_id)[0]
    return observe


class CycleTracker:
    """一轮的会话状态：攒画面事实，按节奏重跑识别与内核，决定轮何时开始、何时结束。

    参数：recipe 已发布工艺；binding 工位绑定；atoms 动作库；source_id 视频源标识；
    cycle 工位配置里的轮切分段（mode、idleTimeoutS、maxDurationS）；observe 观察器
    （见 recognition_observer）；models 要有事实的模型名，缺省取绑定里的全部模型；
    settings 进程级运行参数，缺省用 SETTINGS。

    线程模型：自己不建线程，所有方法都由 StationRuntime 的采样判定线程在 ctrl_lock
    保护下调用（control 方法也从 PC 指令线程进来，同样经这把锁），所以状态字段不需要
    额外加锁。本类不导入任何视觉库，可以脱离 CV 环境单测。

    轮切分（mode='kernel_complete'）：上一轮结束后第一次识别到工步动作即本轮开始；
    内核判定全部必做项完成即本轮结束；idleTimeoutS 内没有任何工步动作按未完成结束；
    maxDurationS 若配置则作为兜底上限（配不配、配多少由工艺与工位配置决定）。
    观察器带 span 方法时（整批作业，见 recognition/batch_actions.py）改按批切分：油箱上台即开始、
    全部搬走才结束（原因记 batch_end）；全部做完或长时间没有动作都不提前结束。
    mode='external' 时只由 request('start'/'end') 开始与结束（扫码、按钮、PLC，目前是看板）。

    判定方式：每个 judgeEveryS 用与离线回放完全相同的 engine.recognize + kernel 重新
    判“本轮开始 → 现在”，不写增量实现，保证实时与回放的结论一致。
    """

    def __init__(self, recipe, binding, atoms, source_id, cycle, observe, models=None, settings=None):
        self.recipe, self.binding, self.atoms, self.source_id = recipe, binding, atoms, source_id
        self.mode, self.idle_timeout = cycle['mode'], cycle.get('idleTimeoutS')
        self.max_duration = cycle.get('maxDurationS')
        self.tuning = (settings or SETTINGS)['live']
        self.observe = observe
        self.batch_span = getattr(observe, 'span', None) if self.mode == 'kernel_complete' else None
        self.facts = {m: {} for m in (models or binding['models'])}
        self.state, self.start, self.last_end, self.now = 'idle', None, None, None
        self.observations, self.snapshot, self.count = [], None, 0
        self.last_view = None  # 最近一拍的内核视图，实时关键帧按它找每一步的首个观察；轮之间为 None
        self.run_id = secrets.token_hex(4)   # Orin 重启后轮序号从 1 重来，靠这段随机串区分前后两次运行
        self.manual = None
        self.manual_obs = []   # 操作员强制跳过（人工注入）的观察，与识别结果分开存放，避免被下一轮识别覆盖

    @property
    def cycle_key(self):
        """进行中这一轮的标识 <随机串>-<轮序号>，只含字母、数字和 -；轮之间为 None。"""
        return f'{self.run_id}-{self.count}' if self.state == 'running' else None

    # 输入 -------------------------------------------------------------------
    def add(self, t, records):
        """记下一帧的画面事实（各模型一条记录），按时间取整作键；t 是流内秒数。"""
        for model, record in records.items():
            self.facts.setdefault(model, {})[round(t, 3)] = record
        self.now = t

    def request(self, action):
        """请下一拍按外部信号开始或结束一轮（扫码、按钮、PLC、看板）。

        参数：action 取 'start' 或 'end'；只置标志，真正切换发生在下一次 step。
        异常：action 非法、已有一轮在进行（start）、当前没有进行中的轮（end）。
        """
        if action not in ('start', 'end'):
            raise ValueError('action 必须是 start 或 end')
        if action == 'start' and self.state == 'running':
            raise ValueError('已有一轮在进行')
        if action == 'end' and self.state != 'running':
            raise ValueError('当前没有进行中的轮')
        self.manual = action

    def check_spec(self, check):
        """按检查项 id 取工艺里的检查项定义（含 requirement、targets、atom）。

        异常：工艺里没有这个检查项时抛 ValueError——不猜也不新建检查项。
        """
        for card in self.recipe['cards']:
            for spec in card['checks']:
                if spec['id'] == check:
                    return spec
        raise ValueError(f'工艺里没有检查项 {check}')

    def inject_manual(self, check, target=None, units=None, by=None, note=None):
        """按人工观察把一步记为已完成（强制跳过），不伪装成识别结果。

        生成一条 provider='manual' 的观察追加到 manual_obs；顺序、前置、证据来源仍由内核判定，
        所以强制跳过并不能绕过工艺要求，只是把“人工看到做了”这件事告诉内核。
        参数：check 检查项 id；target 位置类检查项的目标；units 次数类检查项的完成数量；
        by 操作人，必填，随轮记录留存；note 记为什么跳过，可不填。
        返回：生成的观察字典。
        异常：当前没有进行中的轮；没填操作人；检查项不存在；目标不在绑定里；位置类没给目标；
        次数类没给数量——这些都按规则拒绝，不做默认填充。
        """
        if self.state != 'running' or self.start is None:
            raise ValueError('当前没有进行中的轮')
        by = str(by or '').strip()
        if not by:
            raise ValueError('跳过要填写操作人')
        spec = self.check_spec(check)
        targets = tuple(self.binding['roles'].get(spec['targets'], ()))
        if target is not None and target not in targets:
            raise ValueError(f'{check} 的目标须是 {list(targets)} 之一')
        if target is None and len(targets) == 1:
            target = targets[0]          # 绑定里只有一个目标：没有可选的，直接取它
        requirement = spec.get('requirement') or {}
        if requirement.get('type') == 'coverage' and target is None:
            raise ValueError(f'{check} 要指明目标：{list(targets)}')
        if requirement.get('type') == 'count' and units is None:
            raise ValueError(f'{check} 要填写完成数量')
        start = max(self.now or self.start, self.start)
        observation = {
            'id': f'manual-{self.count}-{len(self.manual_obs) + 1}', 'check': check,
            'source': self.source_id, 'start_s': start, 'end_s': start + self.tuning['manualSpanS'], 'action': spec['atom'],
            'subject': spec['subject'], 'target': target, 'targetOptions': [], 'trusted': True, 'idle': False,
            'status': 'manual', 'confidence': None, 'completed': True,
            'units': int(units) if units is not None else None, 'provider': 'manual',
            'by': by, 'note': note,
        }
        self.manual_obs.append(observation)
        return observation

    def discard(self):
        """复位：丢弃未结束的轮，不写轮记录；下一轮从下一次识别到的动作重新开始。

        返回：被丢弃那轮的开始时间；当时没有进行中的轮则返回 None（复位是幂等的）。
        窗口内的画面事实会按新的时间基线裁掉，避免下一轮误用上一轮的证据。
        """
        if self.state != 'running':
            return None
        started = self.start
        end = max(self.now or started, started + 1e-3)
        self.state, self.last_end, self.start, self.snapshot = 'idle', end, None, None
        self.last_view = None
        self.observations, self.manual_obs = [], []
        self.trim(end)
        return started

    def merged(self, observations):
        """识别到的观察与人工注入的观察合并，按开始时间排序（人工注入的只取本轮内的）。"""
        manual = [o for o in self.manual_obs if o['start_s'] >= self.start - EPS]
        return sorted([*observations, *manual], key=lambda o: (o['start_s'], o['end_s']))

    # 判定 -------------------------------------------------------------------
    def trim(self, before):
        """丢掉 before 之前的画面事实，控制内存；边界判据与识别原语一致，留 EPS 容差。"""
        for records in self.facts.values():
            for t in [t for t in records if t < before - EPS]:
                del records[t]

    def view(self, end_s):
        """把 [本轮开始, end_s] 拼成一次回放视图，交给与离线回放相同的 view / kernel 判定。

        end_s 至少要比开始时间大一点点，否则内核拿到的是空窗口。
        """
        return cycle_view(self.recipe, self.binding, self.atoms, self.observations, self.source_id, self.start,
                          max(end_s, self.start + 1e-3))

    def step(self, now=None):
        """把状态推进到 now（流内秒数），这是轮切分的唯一入口。

        未开始时：先按 idleLookbackS 与上一轮结束时间裁掉旧事实，再判断这一拍是否该开局
        （外部 start 信号，或 kernel_complete 模式下识别到上一轮结束之后的第一个工步动作）。
        进行中：用“本轮开始 → now”重跑识别与内核，发出状态/工步完成/问题事件，再判断该不该结束。
        返回：(事件列表, 已结束的轮或 None)；已结束的轮由调用方落成记录。
        """
        now = self.now if now is None else now
        if now is None:
            return [], None
        events = []
        if self.state == 'idle':
            # 回看窗口既受 idleLookbackS 限制，也不越过上一轮结束点，避免把上一轮的动作算进新轮
            floor = max(now - self.tuning['idleLookbackS'], self.last_end if self.last_end is not None else -1e9)
            self.trim(floor)
            started = None
            if self.manual == 'start':
                started, self.manual = now, None
            elif self.batch_span:
                started = self.batch_span(self.facts, floor, now)[0]
            elif self.mode == 'kernel_complete':
                found = [o for o in self.observe(self.facts, floor, now)
                         if o.get('action') and (self.last_end is None or o['start_s'] >= self.last_end - EPS)]
                if found:
                    # 从最早的那个动作开始算本轮，而不是从现在算，否则开头的工步会被切到轮外
                    started = min(o['start_s'] for o in found)
            if started is None:
                return events, None
            # state 最后赋值：心跳线程随时会读 status()，不能让它读到“进行中”配上一轮的序号
            self.count, self.start, self.state = self.count + 1, started, 'running'
            self.snapshot = None
            events.append({'type': 'cycle_started', 't': started, 'n': self.count, 'cycleKey': self.cycle_key})
        # 每拍都整窗重算，不做增量：这是“实时与回放同结论”的保证
        self.observations = self.merged([o for o in self.observe(self.facts, self.start, now)
                                         if o['start_s'] >= self.start - EPS])
        self.last_view = self.view(now)
        state = open_state(self.last_view, now)
        events += self.changes(state)
        self.snapshot = state
        end, reason = self.end_of_cycle(state, now)
        if end is None:
            return events, None
        return events, self.close(end, reason)

    def end_of_cycle(self, state, now):
        """这一拍该不该结束本轮；返回 (结束时间, 结束原因) 或 (None, None)。

        判定顺序：外部 end 信号 → 内核报全部必做项完成 → 无动作超过 idleTimeoutS →
        超过 maxDurationS；按批切分时中间两项换成“油箱全部搬走”。结束时间取证据真实发生的时间点（如内核给出的完成时刻），
        不取“发现完成的这一拍”，这样轮时长按实际动作算。
        """
        if self.manual == 'end':
            self.manual = None
            return now, 'manual'
        if self.batch_span:
            end = self.batch_span(self.facts, self.start, now)[1]
            if end is not None:
                return max(end, self.start + 1e-3), 'batch_end'
        elif self.mode == 'kernel_complete' and state['complete']:
            return max(state['completionS'] or now, self.start + 1e-3), 'complete'
        # 只在有工步动作的观察上算“最后活动时间”，避免把 idle/噪声观察当成动作
        activity = max((o['end_s'] for o in self.observations if o.get('action')), default=self.start)
        if self.mode == 'kernel_complete' and not self.batch_span and self.idle_timeout and now - activity >= self.idle_timeout:
            return max(activity, self.start + 1e-3), 'idle_timeout'
        if self.max_duration and now - self.start >= self.max_duration:
            return now, 'max_duration'
        return None, None

    def changes(self, state):
        """对比上一拍快照，生成本拍的事件：状态快照本身、新完成的工步、新出现的问题。

        只有“从非 done 变成 done”才算 step_done，问题按 (类型, 检查项, 目标) 去重，
        否则看板会每拍重复弹同一个提示。
        问题自身的类型放在 `issue` 字段：事件的 `type` 固定是 'issue'，两者不能同名，否则会被覆盖。
        轮还没结束时，“没看到／没做全”只是还没做到（PENDING_ISSUES），不当作问题提醒。
        """
        before = self.snapshot
        events = [{'type': 'state', 'cycleKey': self.cycle_key, **state}]
        old = {(n['check'], n['target']): n['state'] for n in before['nodes']} if before else {}
        for n in state['nodes']:
            if n['state'] == 'done' and old.get((n['check'], n['target'])) != 'done':
                events.append({'type': 'step_done', 't': state['t'], 'check': n['check'], 'target': n['target'],
                               'name': n['name']})
        seen = {(i['type'], i.get('label'), i.get('target_id')) for i in before['issues']} if before else set()
        for issue in state['issues']:
            if issue['type'] in PENDING_ISSUES:
                continue
            if (issue['type'], issue.get('label'), issue.get('target_id')) not in seen:
                events.append({**issue, 'type': 'issue', 'issue': issue['type'], 't': state['t']})
        return events

    def force_close(self, reason):
        """在最后一帧强制结束未完成的轮（视频源结束或断开时用）。

        先按 [本轮开始, 最后一帧] 重跑一次识别，保证落盘的证据是完整的，再正常收尾。
        返回：已结束的轮；当时没有进行中的轮则返回 None。
        """
        if self.state != 'running':
            return None
        self.observations = self.merged([o for o in self.observe(self.facts, self.start, self.now)
                                         if o['start_s'] >= self.start - EPS])
        return self.close(max(self.now, self.start + 1e-3), reason)

    def close(self, end, reason):
        """按结束时间做一次已结束判定（closed_judgment），清空本轮状态并返回这一轮。"""
        observations = [o for o in self.observations if o['start_s'] < end - EPS]
        self.observations = observations
        judgment = closed_judgment(self.view(end))
        closed = {'start': self.start, 'end': end, 'reason': reason, 'judgment': judgment,
                  'observations': observations, 'n': self.count}
        self.state, self.last_end, self.start, self.snapshot = 'idle', end, None, None
        self.last_view = None
        self.observations = []
        self.manual_obs = []   # 人工注入只对本轮有效，不能带到下一轮
        self.trim(end)
        return closed

    def status(self):
        """给看板的轮状态快照：是否在进行、轮标识、开始时间、最新帧时间、累计轮数与当前拍状态。"""
        return {'state': self.state, 'cycleKey': self.cycle_key, 'start': self.start, 'now': self.now,
                'cycles': self.count, 'snapshot': self.snapshot}
