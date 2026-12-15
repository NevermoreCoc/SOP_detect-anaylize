"""实时运行时：取流 → 画面事实 → 识别 → 内核判定 → 切成轮 → 写轮记录。

职责与位置：edge.main 装配 LiveManager，LiveManager 为每个工位建一个 StationRuntime；
StationRuntime 起取流、采样判定、预览三种线程，调 CycleTracker 做轮切分与判定，把结果
落成轮记录、关键帧与事件，经 EventHub 分发给本机 SSE / WebSocket 与看板上报。
边界：不含识别算法与判定规则——识别只走 edge.core.recognition.engine，判定只走
edge.core.kernel（经 edge.records.judging）；本模块只管时序、线程、控制指令与落盘，
不另写第二套判定，也不做合规统计（统计在 PC / 看板侧）。
轮切分规则见 CycleTracker；控制指令（暂停／复位／跳过／抓拍／清缓存）语义见
StationRuntime 的 pause、resume、reset、skip、capture、clear_cache。
"""
import collections
import datetime
import functools
import threading
import time
import traceback
from pathlib import Path

from edge.records import cycles
from edge.records.judging import closed_judgment, cycle_view, open_state
from edge.runtime.events import EventHub
from edge.settings import SETTINGS
from edge.station import runtime_state, stations, workorders
from edge.core.run.videos import file_sha256

EPS = 1e-6


def recognition_observer(recipe, binding, source_id, frame_size, development_trust=()):
    """造一个“看某段时间内缓冲画面事实”的观察器；识别只走 edge.core.recognition.engine。

    参数：recipe 已发布工艺；binding 工位绑定；source_id 这路视频在绑定里的源标识；
    frame_size 帧尺寸 (宽, 高)，或返回它的无参函数——实时相机在首帧到达前还不知道尺寸，
    传函数可等到真正判定时再取值；development_trust 只放行的开发期检查项。
    返回：observe(facts, start_s, end_s) -> 观察列表；窗口里没有可用帧时返回空列表。
    异常：工艺或识别配置不合法时由 engine 抛出 ValueError；尺寸始终拿不到（相机一直没出帧）
    时抛 ValueError，说明无法把归一化关键点还原成像素。
    视觉库（ultralytics 等）在函数体内按需导入，导入本模块不会拉起推理栈。
    """
    from edge.core.recognition.engine import build_frames, recognize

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
        self.facts = {m: {} for m in (models or binding['models'])}
        self.state, self.start, self.last_end, self.now = 'idle', None, None, None
        self.observations, self.snapshot, self.count = [], None, 0
        self.manual = None
        self.manual_obs = []   # 操作员强制跳过（人工注入）的观察，与识别结果分开存放，避免被下一轮识别覆盖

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
        by / note 记录是谁、为什么注入，便于复核追溯。
        返回：生成的观察字典。
        异常：当前没有进行中的轮；检查项不存在；目标不在绑定里；位置类没给目标；
        次数类没给数量——这些都按规则拒绝，不做默认填充。
        """
        if self.state != 'running' or self.start is None:
            raise ValueError('当前没有进行中的轮')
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
            elif self.mode == 'kernel_complete':
                found = [o for o in self.observe(self.facts, floor, now)
                         if o.get('action') and (self.last_end is None or o['start_s'] >= self.last_end - EPS)]
                if found:
                    # 从最早的那个动作开始算本轮，而不是从现在算，否则开头的工步会被切到轮外
                    started = min(o['start_s'] for o in found)
            if started is None:
                return events, None
            self.state, self.start, self.count = 'running', started, self.count + 1
            self.snapshot = None
            events.append({'type': 'cycle_started', 't': started, 'n': self.count})
        # 每拍都整窗重算，不做增量：这是“实时与回放同结论”的保证
        self.observations = self.merged([o for o in self.observe(self.facts, self.start, now)
                                         if o['start_s'] >= self.start - EPS])
        state = open_state(self.view(now), now)
        events += self.changes(state)
        self.snapshot = state
        end, reason = self.end_of_cycle(state, now)
        if end is None:
            return events, None
        return events, self.close(end, reason)

    def end_of_cycle(self, state, now):
        """这一拍该不该结束本轮；返回 (结束时间, 结束原因) 或 (None, None)。

        判定顺序：外部 end 信号 → 内核报全部必做项完成 → 无动作超过 idleTimeoutS →
        超过 maxDurationS。结束时间取证据真实发生的时间点（如内核给出的完成时刻），
        不取“发现完成的这一拍”，这样轮时长按实际动作算。
        """
        if self.manual == 'end':
            self.manual = None
            return now, 'manual'
        if self.mode == 'kernel_complete' and state['complete']:
            return max(state['completionS'] or now, self.start + 1e-3), 'complete'
        # 只在有工步动作的观察上算“最后活动时间”，避免把 idle/噪声观察当成动作
        activity = max((o['end_s'] for o in self.observations if o.get('action')), default=self.start)
        if self.mode == 'kernel_complete' and self.idle_timeout and now - activity >= self.idle_timeout:
            return max(activity, self.start + 1e-3), 'idle_timeout'
        if self.max_duration and now - self.start >= self.max_duration:
            return now, 'max_duration'
        return None, None

    def changes(self, state):
        """对比上一拍快照，生成本拍的事件：状态快照本身、新完成的工步、新出现的问题。

        只有“从非 done 变成 done”才算 step_done，问题按 (类型, 检查项, 目标) 去重，
        否则看板会每拍重复弹同一个提示。
        """
        before = self.snapshot
        events = [{'type': 'state', **state}]
        old = {(n['check'], n['target']): n['state'] for n in before['nodes']} if before else {}
        for n in state['nodes']:
            if n['state'] == 'done' and old.get((n['check'], n['target'])) != 'done':
                events.append({'type': 'step_done', 't': state['t'], 'check': n['check'], 'target': n['target'],
                               'name': n['name']})
        seen = {(i['type'], i.get('label'), i.get('target_id')) for i in before['issues']} if before else set()
        for issue in state['issues']:
            if (issue['type'], issue.get('label'), issue.get('target_id')) not in seen:
                events.append({'type': 'issue', 't': state['t'], **issue})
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
        self.observations = []
        self.manual_obs = []   # 人工注入只对本轮有效，不能带到下一轮
        self.trim(end)
        return closed

    def status(self):
        """给看板的轮状态快照：是否在进行、开始时间、最新帧时间、累计轮数与当前拍状态。"""
        return {'state': self.state, 'start': self.start, 'now': self.now, 'cycles': self.count,
                'snapshot': self.snapshot}


FONT_PATHS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
              '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc')


def labelled_boxes(records, binding, names, focus=None):
    """从一帧的检测记录里挑出属于工艺对象的框，并按工艺的叫法给出标签。

    参数：records 各模型的检测记录（模型名 → 含 predictions 的记录）；binding 工位绑定
    （objects 里登记模型与类别名）；names 对象名的展示名，缺就用对象 id；focus 只显示
    当前步骤需要的对象，给 None 时显示所有绑定对象。
    返回：[(bbox_xyxy, 标签), ...]；类别名对不上绑定的一律不画，避免把无关检测当证据。
    """
    found = []
    for obj, spec in binding.get('objects', {}).items():
        if focus is not None and obj not in focus:
            continue
        record = records.get(spec.get('model'))
        if not record or 'predictions' not in record:
            continue
        for p in record['predictions']:
            if p['class_name'] in spec.get('classes', ()):
                found.append((p['bbox_xyxy'], names.get(obj, obj)))
    return found


@functools.lru_cache(maxsize=4)
def label_font(size):
    """找一个能画中文的字体并缓存（按字号最多缓存 4 个）；找不到时返回 None。

    返回 None 不报错：这类机器上预览框照画、只是不写字，不因为缺字体就让实时识别起不来。
    """
    from PIL import ImageFont
    for path in FONT_PATHS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return None   # 没有中文字体：只画框不写字（在边缘机上装 fonts-noto-cjk 可解决）


def draw_preview(frame, boxes, width):
    """把一帧缩到指定宽度、画上对象框和中文标签，返回 JPEG 字节。

    参数：frame BGR 原帧；boxes 来自 labelled_boxes 的 (框, 标签)；width 目标宽度，
    比原帧宽时按原尺寸处理。
    返回：JPEG 字节；编码失败返回 None（预览丢一帧不影响判定）。
    标注重叠时标签画在框的上方，放不下就贴到画面顶部。
    """
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    image = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame.copy()
    for box, _ in boxes:
        x0, y0, x1, y1 = (int(v * scale) for v in box)
        cv2.rectangle(image, (x0, y0), (x1, y1), (255, 200, 60), 2)
    font = label_font(15)
    if boxes and font is not None:
        canvas = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        pen = ImageDraw.Draw(canvas)
        for box, label in boxes:
            x0, y0 = int(box[0] * scale), int(box[1] * scale)
            left, top, right, bottom = pen.textbbox((x0, 0), label, font=font)
            y = max(0, y0 - (bottom - top) - 6)
            pen.rectangle((x0, y, x0 + right - left + 8, y + bottom - top + 6), fill=(60, 200, 255))
            pen.text((x0 + 4, y + 3 - top), label, font=font, fill=(10, 10, 10))
        image = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return data.tobytes() if ok else None


def small_jpeg(frame, width=480):
    """把帧缩成小 JPEG 当关键帧；返回字节，编码失败返回 None。质量偏低是为省磁盘与上报带宽。"""
    import cv2
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    image = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return data.tobytes() if ok else None


class PreviewWorker:
    """预览线程：在采样判定线程之外，按 previewFps 把源的最新帧画好推给事件总线。

    预览是给人看的，不是证据：来不及画就丢掉旧的，绝不阻塞取流与判定。
    参数：runtime 所属的 StationRuntime，借用它的 source、settings、hub、preview 与 focus()。
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.records = {}          # 采样线程每帧回填的检测记录，预览只读它画框
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name=f'preview-{runtime.station["id"]}', daemon=True)

    def start(self):
        """启动预览线程（守护线程，不阻住进程退出）。"""
        self.thread.start()

    def run(self):
        """循环取源的最新帧，按 previewFps 节流后画框编码并 put_jpeg；出错就把工位标成 error 并停掉自己。"""
        latest = self.runtime.source.latest
        every = 1.0 / self.runtime.settings['previewFps']
        next_frame, last = 1, -1e9
        try:
            while not self.stop_event.is_set():
                # 按帧号推进而不是按时间，避免同一帧被反复画；超时返回 None 就再等下一帧
                got = latest.at_or_after(0.0, timeout=0.5, frame_min=next_frame)
                if got is None:
                    continue
                frame, t, frame_no = got
                next_frame = frame_no + 1
                if t - last < every - EPS:
                    continue
                data = self.runtime.preview(
                    frame, labelled_boxes(self.records, self.runtime.binding, self.runtime.recipe.get('objects', {}),
                                          self.runtime.focus()), self.runtime.settings['previewWidth'])
                if data:
                    self.runtime.hub.put_jpeg(data)
                last = t
        except Exception as error:
            self.runtime.state, self.runtime.error = 'error', f'{type(error).__name__}: {error}'
            traceback.print_exc()
            self.runtime.stop_event.set()

    def stop(self):
        """停预览线程并最多等 2 秒；预览卡住不应拖慢整个工位的退出。"""
        self.stop_event.set()
        self.thread.join(timeout=2)


class StationRuntime:
    """一个工位的实时运行实例：在后台线程里跑取流 → 采样 → 识别 → 内核 → 轮记录。

    线程模型：本类最多三条线程，都是守护线程，互不阻塞。
    - 取流线程：在 video_source 里（RtspSource、UsbSource 或 FileSource 的实时泵），只负责把
      最新帧放进 LatestFrame，消费者慢就丢帧，与真相机行为一致。
    - 采样判定线程：本类的 run/loop，按 sampleIntervalS 或每 sampleEveryFrames 帧取一次，
      送 FrameFacts 提事实、喂 CycleTracker、按 judgeEveryS 触发判定，并写关键帧环。
    - 预览线程：PreviewWorker，按 previewFps 画预览推给事件总线。
    ctrl_lock 只保护“控制指令 vs 采样判定线程”共享的那几个字段（tracker、paused、ring、last_frame）。

    参数：station 工位配置；recipe/binding 上线的工艺与绑定；atoms 动作库；source_factory
    造视频源；facts_factory 造 FrameFacts；cycle_store 轮记录存储；hub 事件总线；observe
    观察器，None 时按本工位绑定现造；preview/keyframe 出图函数；clock 单调时钟；
    engine_fingerprints 引擎指纹（写进轮记录便于追溯）；app_settings 进程级运行参数。
    异常：初始化阶段的问题（缺引擎、绑定不符）在 run 里捕获并记到 state/error，由看板展示，
    服务本身继续运行。
    """

    def __init__(self, station, recipe, binding, atoms, source_factory, facts_factory, cycle_store, hub,
                 observe=None, preview=draw_preview, keyframe=small_jpeg, clock=time.monotonic, engine_fingerprints=None,
                 app_settings=None):
        self.station, self.recipe, self.binding, self.atoms = station, recipe, binding, atoms
        self.settings = stations.runtime(station)
        self.app_settings = app_settings or SETTINGS
        self.source_factory, self.facts_factory = source_factory, facts_factory
        self.cycle_store, self.hub, self.observe = cycle_store, hub, observe
        self.preview, self.keyframe, self.clock = preview, keyframe, clock
        self.engine_fingerprints = engine_fingerprints or {}
        self.source_id = stations.source_id(station, binding)
        self.state, self.error, self.source, self.tracker = 'starting', None, None, None
        self.stop_event, self.thread = threading.Event(), None
        self.processed, self.rate, self.lag, self.last_cycle = 0, None, None, None
        self.ring = collections.deque()   # 内存里的关键帧环：(流内秒数, JPEG)，只保留回看窗口内的
        self.pending = []
        self.preview_worker = None
        self.paused = False
        self.last_frame = None       # 最近一帧采样帧，抓拍指令就存它
        self.ctrl_lock = threading.Lock()   # 控制指令线程与采样判定线程之间的互斥
        self.source_state = None     # 记住上一次的相机状态，状态变化才发 camera_lost/restored 事件

    def start(self):
        """起采样判定线程（工位线程），立即返回。"""
        self.thread = threading.Thread(target=self.run, name=f'station-{self.station["id"]}', daemon=True)
        self.thread.start()

    def stop(self):
        """停采样判定线程，最多等 15 秒（要留时间收尾写最后一轮记录）。"""
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=15)

    def request(self, action):
        """转达外部开/停轮信号（'start' / 'end'），只对 external 模式的工位有意义。

        异常：运行时还没建好 CycleTracker（还在 loading）时抛 ValueError。
        """
        if self.tracker is None:
            raise ValueError('实时识别尚未就绪')
        self.tracker.request(action)

    # 控制指令（PC / 看板下发）------------------------------------------------
    def control(self, action, data=None):
        """执行一条控制指令，返回执行后的工位状态。

        参数：action 取 pause / resume / reset / skip / capture / clear_cache；
        data 给 skip 用（check、target、units、by、note）。
        异常：action 不认识；运行时未就绪；skip 缺参数或参数不合工艺要求。
        语义分工：暂停只停采样与判定，取流和预览照旧；抓拍与清缓存是运维动作，不影响判定。
        """
        handlers = {'pause': lambda: self.pause(), 'resume': lambda: self.resume(),
                    'reset': lambda: self.reset(), 'skip': lambda: self.skip(data or {}),
                    'capture': lambda: self.capture(), 'clear_cache': lambda: self.clear_cache()}
        if action not in handlers:
            raise ValueError(f'action 必须是 {tuple(handlers)} 之一')
        return handlers[action]()

    def pause(self):
        """暂停：只停采样与判定，相机继续取流、预览继续刷新，人还能看到现场画面。

        暂停期间不攒事实也不推进轮，所以不会产生“相机卡住”的假证据；恢复后按原轮继续。
        异常：运行时未就绪。
        """
        if self.tracker is None:
            raise ValueError('实时识别尚未就绪')
        with self.ctrl_lock:
            self.paused = True
        return self.status()

    def resume(self):
        """恢复采样与判定；返回工位状态。

        异常：运行时未就绪。
        """
        if self.tracker is None:
            raise ValueError('实时识别尚未就绪')
        with self.ctrl_lock:
            self.paused = False
        return self.status()

    def reset(self):
        """复位：丢弃未结束的轮且不写轮记录，下一轮从下一次识别到的动作重新开始。

        丢弃时发一条 cycle_discarded 事件，让看板知道这一轮是被人工作废的、不是漏报。
        异常：运行时未就绪。
        """
        with self.ctrl_lock:
            if self.tracker is None:
                raise ValueError('实时识别尚未就绪')
            started = self.tracker.discard()
        if started is not None:
            self.hub.publish({'type': 'cycle_discarded', 'station': self.station['id'], 'start': started})
        return self.status()

    def skip(self, data):
        """强制跳过：按人工观察把一步注入为已完成（不是伪造识别结果）。

        参数：data 至少要有 check；位置类检查项要 target，次数类检查项要 units；
        by / note 记录是谁、为什么跳过。
        注入后立刻补判一拍，让看板马上看到这一步的变化，不用等下一个 judgeEveryS。
        异常：没给 check、运行时未就绪、或内核拒绝该注入（目标不在绑定里、缺数量等）。
        """
        check = str(data.get('check') or '').strip()
        if not check:
            raise ValueError('请指明要跳过的检查项 check')
        with self.ctrl_lock:
            if self.tracker is None:
                raise ValueError('实时识别尚未就绪')
            self.tracker.inject_manual(check, target=data.get('target'), units=data.get('units'),
                                       by=data.get('by'), note=data.get('note'))
            if self.tracker.now is not None:
                # 人工观察占 manualSpanS 那么一小段，判定点要落在它之后才算进去
                self.judge(self.tracker.now + self.app_settings['live']['manualSpanS'] + EPS)
        return self.status()

    def capture(self):
        """抓拍：把最近一帧采样帧存成 JPEG，返回 {file, at, sourceTimeS}。

        存在 platform_data/stations/<工位>/captures/ 下；这是运维取证用的图片，
        不进轮记录、也不是判定证据。文件名带微秒，同一秒内多次抓拍不会互相覆盖。
        异常：还没有采到画面；编码失败。
        """
        with self.ctrl_lock:
            frame = self.last_frame
        if frame is None:
            raise ValueError('还没有实时画面')
        import cv2
        ok, data = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise ValueError('抓拍编码失败')
        folder = self.cycle_store.station_dir(self.station['id']) / 'captures'
        folder.mkdir(parents=True, exist_ok=True)
        name = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.jpg'
        (folder / name).write_bytes(data.tobytes())
        with self.ctrl_lock:
            t = self.tracker.now if self.tracker else None
        return {'file': f'captures/{name}', 'at': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                'sourceTimeS': t}

    def clear_cache(self):
        """清空缓存：只清内存里的关键帧环，已写盘的轮记录与关键帧不动；返回清掉的帧数。"""
        with self.ctrl_lock:
            cleared = len(self.ring)
            self.ring.clear()
        return {'cleared': cleared}

    def status(self):
        """工位当前状态快照，给本机接口与看板心跳共用。

        含运行状态与错误、视频源描述（不含凭据）、采样速率与已处理帧数、暂停标志、
        当前轮状态、上一轮摘要、工单与操作员、记录来源（live / replay）与上线版本。
        """
        return {'state': self.state, 'error': self.error,
                'source': self.source.describe() if self.source else None,
                'samplesPerS': self.rate, 'processed': self.processed, 'paused': self.paused,
                'cycle': self.tracker.status() if self.tracker else None, 'lastCycle': self.last_cycle,
                'workorder': self.workorder(), 'operator': self.operator(),
                'recordSource': self.record_source(), 'deploy': self.station['deploy']}

    def workorder(self):
        """当前生效的工单，没有则 None（不编造工单号）。"""
        return workorders.current(self.cycle_store, self.station['id'])

    def operator(self):
        """当前登记在岗的操作员，没有则 None。"""
        return workorders.operator(self.cycle_store, self.station['id'])

    def record_source(self):
        """记录来源：RTSP／MVS／USB 实拍记 live，录像回放记 replay（轮记录里要能区分）。"""
        return 'live' if self.station['source']['kind'] in ('rtsp', 'mvs', 'usb') else 'replay'

    def run(self):
        """工位线程主体：装配事实提取与视频源、建 CycleTracker、起预览线程、进采样判定循环，最后收尾。

        失败不抛出到线程外——错误记进 state/error 交给看板，服务继续跑其它工位；
        finally 里一定会停预览线程、关视频源、关事实提取（释放推理会话与显存）。
        """
        facts = None
        try:
            self.state = 'loading'
            facts = self.facts_factory()       # 模型与推理会话在这里才加载，加载慢也不挡服务启动
            self.source = self.source_factory()
            if self.observe is None:
                # 实时相机刚打开时 size 还是 None（首帧未到）；传取值函数，判定时再取真实尺寸
                self.observe = recognition_observer(self.recipe, self.binding, self.source_id,
                                                    lambda: self.source.size,
                                                    self.station.get('developmentTrust', ()))
            self.tracker = CycleTracker(self.recipe, self.binding, self.atoms, self.source_id, self.station['cycle'],
                                        self.observe, settings=self.app_settings)
            self.state = 'running'
            if hasattr(self.source, 'latest') and getattr(self.source, 'realtime', True):
                self.preview_worker = PreviewWorker(self)
                self.preview_worker.start()
            self.loop(facts)
            if self.tracker.state == 'running':
                # 人工停机时还没结束的轮不算结果，所以不写记录，只发事件告诉看板它被作废了
                self.hub.publish({'type': 'cycle_discarded', 'station': self.station['id'], 'start': self.tracker.start})
            self.state = 'stopped'
        except Exception as error:   # 错误显示在看板上，服务本身不停
            self.state, self.error = 'error', f'{type(error).__name__}: {error}'
            traceback.print_exc()
        finally:
            if self.preview_worker:
                self.preview_worker.stop()
            if self.source:
                self.source.close()
            if facts is not None:
                facts.close()

    def loop(self, facts):
        """采样判定主循环：取帧 → 提事实 → 喂 tracker → 预览/关键帧 → 按节奏判定 → 统计速率。

        采样节奏二选一：配了 sampleEveryFrames 就按帧号推进（适合固定帧率的相机，节拍更稳），
        否则按 sampleIntervalS 按时间推进。取帧超时只是等下一帧，不推进时钟，避免“空转”。
        暂停标志在两处检查：进入循环前与拿到帧后，保证暂停期间既不提事实也不推进轮。
        """
        interval, judge_every = self.settings['sampleIntervalS'], self.settings['judgeEveryS']
        frame_every = self.settings.get('sampleEveryFrames')
        preview_every = 1.0 / self.settings['previewFps']
        next_t, next_frame, last_judge, last_preview, last_key = 0.0, 1, None, -1e9, -1e9
        window_start, window_count = self.clock(), 0
        while not self.stop_event.is_set():
            if self.paused:             # 操作员按了暂停：取流继续，但不攒任何事实
                self.stop_event.wait(0.05)
                continue
            got = self.source.frame_at_or_after(next_t, timeout=1.0,
                                                frame_min=next_frame if frame_every else None)
            if got is None:
                self.watch_source()
                if getattr(self.source, 'state', None) == 'ended':
                    self.finish()       # 非循环录像放完：把未结束的轮按最后一帧收尾
                    return
                continue
            self.watch_source()
            if frame_every:
                frame, t, frame_no = got
            else:
                frame, t = got
            if self.paused:
                continue
            records = facts.sample(frame, round(t, 3), t)
            self.last_frame = frame
            with self.ctrl_lock:
                self.tracker.add(t, records)
            self.processed += 1
            window_count += 1
            if frame_every:
                next_frame = frame_no + frame_every
            else:
                next_t = t + interval
            if self.preview_worker:
                self.preview_worker.records = records   # 有独立预览线程时只把记录交给它画
            elif t - last_preview >= preview_every:
                data = self.preview(frame, labelled_boxes(records, self.binding, self.recipe.get('objects', {}),
                                                          self.focus()), self.settings['previewWidth'])
                if data:
                    self.hub.put_jpeg(data)
                last_preview = t
            if t - last_key >= self.app_settings['live']['keyframeEveryS']:
                data = self.keyframe(frame)
                if data:
                    self.ring.append((t, data))
                last_key = t
            if last_judge is None or t - last_judge >= judge_every:
                with self.ctrl_lock:
                    self.judge(t)
                last_judge = t
            # 每两秒算一次实际采样速率：看板上能看出算力是否跟得上
            elapsed = self.clock() - window_start
            if elapsed >= 2.0:
                self.rate, window_start, window_count = round(window_count / elapsed, 2), self.clock(), 0

    def watch_source(self):
        """把相机掉线／恢复发成事件（异常上报：相机断线），只在状态真的变化时发一次。

        第一次观察只记基线不发事件：刚启动时状态从 None 变成什么都是正常的初始化。
        """
        state = getattr(self.source, 'state', None)
        if state == self.source_state:
            return
        previous, self.source_state = self.source_state, state
        if previous is None:
            return
        if state == 'reconnecting':
            self.hub.publish({'type': 'camera_lost', 'station': self.station['id'],
                              'error': getattr(self.source, 'error', None)})
        elif state == 'streaming' and previous == 'reconnecting':
            self.hub.publish({'type': 'camera_restored', 'station': self.station['id']})

    def judge(self, t):
        """推进一拍：让 tracker 判定、把事件发到总线、结束的轮写盘并上报，最后裁剪关键帧环。

        调用方必须持有 ctrl_lock（控制指令也会直接调它）。关键帧环只保留回看窗口内的帧，
        太老的帧既不会被 save_keyframes 用到，也白占内存。
        """
        events, closed = self.tracker.step(t)
        for event in events:
            self.hub.publish({**event, 'station': self.station['id']})
        if closed:
            self.publish_closed(self.write(closed))
        keep_from = (self.tracker.start if self.tracker.state == 'running' else t) \
            - self.app_settings['live']['idleLookbackS']
        while self.ring and self.ring[0][0] < keep_from:
            self.ring.popleft()

    def focus(self):
        """当前要关注的对象集合：进行中或即将要做的步骤涉及的对象；轮之间返回 None（画全部）。

        只给预览画框用，不参与判定——少画几个框不影响结论，少算一步才会。
        """
        snapshot = self.tracker.snapshot if self.tracker else None
        if not snapshot:
            return None
        due = {n['check'] for n in snapshot['next']}
        return {o for n in snapshot['nodes'] if n['state'] == 'active' or n['check'] in due for o in n.get('objects', ())}

    def publish_closed(self, record):
        """把刚结束的一轮发成 cycle_closed 事件：摘要给看板首屏，steps 给明细表。

        只挑看板要显示的字段，整条记录与关键帧由上报模块单独发，避免事件里塞大对象。
        """
        self.last_cycle = {k: record[k] for k in ('id', 'startedAt', 'durationS', 'result', 'endReason')}
        self.hub.publish({'type': 'cycle_closed', 'station': self.station['id'], **self.last_cycle,
                          'workorder': record.get('workorder'), 'operator': record.get('operator'),
                          'issues': record['issues'],
                          'steps': [{k: step.get(k) for k in ('check', 'target', 'name', 'status', 'outcome',
                                                              'confidence', 'startS', 'completedS', 'standardS')}
                                    for step in record['steps']]})

    def finish(self):
        """非循环录像播完：按最后一帧结束未完成的轮，结束原因记 window_end，然后写记录上报。"""
        closed = self.tracker.force_close('window_end')
        if closed:
            self.publish_closed(self.write(closed))

    def write(self, closed):
        """把已结束的轮落成轮记录（sop.cycle.v1）并追加到 cycles.jsonl，返回落盘后的记录。

        轮内时间换算成墙上时间用视频源的 wall_time，录像回放也一样，保证记录时间可追。
        追溯信息（工单号、操作员、引擎指纹、采样参数）随记录一起写；没有的留空，不编造。
        """
        started_at = datetime.datetime.fromtimestamp(self.source.wall_time(closed['start'])).astimezone()
        started_iso = started_at.isoformat(timespec='seconds')
        cycle_id = self.cycle_store.new_id(self.station['id'], started_iso)
        keyframes = self.save_keyframes(cycle_id, closed)
        record = cycles.build_record(
            closed['judgment'], station=self.station['id'], source=self.record_source(), recipe=self.recipe,
            binding=self.binding, started_at=started_iso, window={'start_s': closed['start'], 'end_s': closed['end']},
            end_reason=closed['reason'], cycle_id=cycle_id, development_trust=self.station.get('developmentTrust', ()),
            keyframes=keyframes, shift=stations.shift_of(self.station, started_at.strftime('%H:%M')),
            video_sha=self.station['source'].get('video'),
            extra={'runtime': {'device': self.settings['device'], 'engines': self.settings['engines'],
                               'engineSha256': self.engine_fingerprints,
                               'sampleIntervalS': self.settings['sampleIntervalS'],
                               'sampleEveryFrames': self.settings.get('sampleEveryFrames')},
                   # 追溯：这一轮属于哪张工单、哪位操作员（没有就留空，不编造）
                   'workorder': (self.workorder() or {}).get('number'),
                   'operator': (self.operator() or {}).get('id')})
        return self.cycle_store.append(record)

    def save_keyframes(self, cycle_id, closed):
        """给有观察的每个节点存一张证据帧：内存环里离该节点首个观察中点最近的那一帧。

        返回：{节点键: {'file': 文件名, 't': 帧时间}}；节点键是 check 或 check@target。
        距离阈值取 max(5.0, 该观察时长)：差太远的帧不能当证据，宁可这张节点没有关键帧，
        也不拿无关画面凑数。
        """
        if not self.ring:
            return {}
        by_id = {o['id']: o for o in closed['judgment']['observations']}
        folder = self.cycle_store.keyframe_dir(self.station['id'], cycle_id)
        saved = {}
        for node in closed['judgment']['nodes']:
            first = next((by_id[o] for o in node['observations'] if o in by_id), None)
            if first is None:
                continue
            mid = (first['start_s'] + first['end_s']) / 2
            t, data = min(self.ring, key=lambda item: abs(item[0] - mid))
            if abs(t - mid) > max(5.0, (first['end_s'] - first['start_s'])):
                continue
            key = f"{node['check']}@{node['target']}" if node.get('target') else node['check']
            # 文件名里不能带 @ 和特殊字符，用双下划线分隔检查项与目标
            name = f"{key.replace('@', '__')}.jpg"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
            saved[key] = {'file': name, 't': t}
        return saved


class LiveManager:
    """一个服务进程里所有工位运行时的管理器：启停、重载、转发控制指令、按工位给事件总线。

    模型与引擎的加载发生在各工位自己的运行时线程里，这里只做装配与校验，所以 start()
    很快返回。每个工位只有一个 EventHub，本机 SSE、WebSocket 与看板上报都挂在它上面。
    线程模型：本类不建线程，只持有运行时的引用；lock 只保护 runtimes / hubs 这两个字典。
    """

    def __init__(self, cycle_store, configs, data_root, registry, root, atoms_loader, runtime_factory=None,
                 app_settings=None):
        self.cycle_store, self.configs, self.data_root = cycle_store, configs, data_root
        self.registry, self.root, self.atoms_loader = registry, root, atoms_loader
        self.app_settings = app_settings or SETTINGS
        self.runtimes, self.hubs, self.lock = {}, {}, threading.Lock()
        self.runtime_factory = runtime_factory or self.default_runtime

    def hub(self, station_id):
        """取（必要时新建）该工位的事件总线；同一个工位永远只有一条总线。"""
        with self.lock:
            return self.hubs.setdefault(station_id, EventHub())

    def default_runtime(self, station, recipe, binding, hub):
        """默认装配：按工位配置的引擎与设备造 FrameFacts，按视频源配置造取流源，算好引擎指纹。

        异常：配置里列的引擎文件在本机不存在时抛 ValueError——engine 只能在构建它的设备上
        用，缺了必须在本机重新导出，不能悄悄降级。
        """
        from edge.core.facts.extract import FrameFacts
        from edge.runtime.video_source import open_source
        settings = stations.runtime(station)
        missing = [p for p in settings['engines'].values() if not (Path(self.root) / p).exists()]
        if missing:
            raise ValueError(f'找不到推理引擎文件：{missing}（在本机用 deploy/orin/export_engines.py 生成）')
        return StationRuntime(
            station, recipe, binding, self.atoms_loader(), hub=hub, cycle_store=self.cycle_store,
            source_factory=lambda: open_source(station, self.data_root, self.registry, self.root),
            facts_factory=lambda: FrameFacts(binding, settings['device'], settings['engines'], self.root),
            engine_fingerprints={m: file_sha256(Path(self.root) / p) for m, p in settings['engines'].items()},
            app_settings=self.app_settings)

    def start(self, station_id, by='system', initially_paused=False):
        """启动一个工位的实时识别，返回启动后的状态快照。

        参数：station_id 工位标识；by 谁触发的（写进 deployments.jsonl 与 runtime.json 用于追溯）；
        initially_paused 为 true 时运行时一就绪就处于暂停态（恢复上次的暂停状态用）。
        异常：该工位已在运行；工位配置有问题（见 stations.errors）；或者 kernel_complete 模式
        没配 idleTimeoutS——那样未完成的轮永远不会结束，必须挡在启动前。
        启动成功后把“该工位应在跑”的期望状态落盘，服务重启后由 restore 自动拉起。
        """
        with self.lock:
            current = self.runtimes.get(station_id)
            if current and current.thread and current.thread.is_alive():
                raise ValueError('该工位的实时识别已在运行')
        station = stations.load(station_id, self.configs)
        problems = stations.errors(station, self.configs)
        if problems:
            raise ValueError('；'.join(problems))
        if station['cycle']['mode'] == 'kernel_complete' and not station['cycle'].get('idleTimeoutS'):
            raise ValueError('按末步完成切分时必须配置 cycle.idleTimeoutS，否则未完成的轮永远不会结束')
        recipe, binding = stations.published(station, self.configs)
        runtime = self.runtime_factory(station, recipe, binding, self.hub(station_id))
        if initially_paused:
            runtime.paused = True        # 运行时线程进 loop 前就置位，一就绪就是暂停态
        with self.lock:
            self.runtimes[station_id] = runtime
        self.cycle_store.add_deployment(station_id, 'runtime_start', station['deploy'], by,
                                        f"source={station['source']['kind']}")
        runtime.start()
        runtime_state.set_running(self.cycle_store, station_id, True, by=by, paused=initially_paused)
        return runtime.status()

    def stop(self, station_id, persist=True):
        """停一个工位的运行时并把它从表里摘掉；未在运行时抛 ValueError。

        persist 为 true（平台 / 看板显式停止）时把期望状态落盘为 stopped，服务重启后
        不会被 restore 又拉起来；persist 为 false（进程收尾 stop_all 与换型 reload 的内部
        调用）只停线程，不动期望状态——这样 Orin 重启后还能恢复到上次在跑的状态。
        持久化意图优先于 autostart：平台停过的工位重启后不会被默认启动项又拉起来。
        """
        with self.lock:
            runtime = self.runtimes.pop(station_id, None)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        runtime.stop()
        if persist:
            runtime_state.set_running(self.cycle_store, station_id, False)
        return {'state': 'stopped'}

    def restore(self, autostart=()):
        """启动时恢复上次的运行时状态：持久化说要跑的工位拉起来，暂停位也复原。

        参数：autostart 是 settings.json 的默认启动项（命令行 / 配置），只在该工位从没
        持久化记录时作为回退——一旦平台停过某个工位（落了 running=false），重启后就不会
        被 autostart 又拉起来，持久化意图优先。单个工位恢复失败只打印，不牵连其他工位，
        与原 autostart 的容错一致；失败的工位其持久化意图保留，下次重启仍会重试。
        返回成功启动的工位 id 列表。
        """
        started = []
        for station_id in stations.list_ids(self.configs):
            saved = runtime_state.desired(self.cycle_store, station_id)
            if saved is None:
                should_run, paused = station_id in autostart, False
            else:
                should_run, paused = saved['running'], saved['paused']
            if not should_run:
                continue
            try:
                self.start(station_id, 'restore' if saved else 'autostart', initially_paused=paused)
            except (KeyError, ValueError) as error:
                print(f'工位 {station_id} 恢复运行失败：{error}', flush=True)
                continue
            started.append(station_id)
        return started

    def reload(self, station_id):
        """换型后重载：正在运行就重启（进行中的轮按未结束处理，不写记录），没运行就只回状态。

        重载会保留上次的暂停位：换型前是暂停的，换型后仍暂停，不让一次版本切换打断
        操作员配置的运行状态。
        """
        with self.lock:
            running = station_id in self.runtimes
        if running:
            paused = (runtime_state.desired(self.cycle_store, station_id) or {}).get('paused', False)
            self.stop(station_id, persist=False)   # 换型不是操作员停止，别把“在跑”的意图抹掉
            return self.start(station_id, 'deploy', initially_paused=paused)
        return self.status(station_id)

    def request(self, station_id, action):
        """把开/停轮信号转给运行时；未运行时抛 ValueError。"""
        with self.lock:
            runtime = self.runtimes.get(station_id)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        runtime.request(action)
        return runtime.status()

    def control(self, station_id, action, data=None):
        """控制指令：start 开始一轮，其余交给运行时的 control（暂停、复位、跳过、抓拍、清缓存）。

        异常：该工位没有在运行实时识别时抛 ValueError；其余异常由运行时抛出。
        pause / resume 成功后把暂停位落盘，服务重启后由 restore 复原。
        """
        with self.lock:
            runtime = self.runtimes.get(station_id)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        if action == 'start':
            runtime.request('start')
            return runtime.status()
        result = runtime.control(action, data)
        if action == 'pause':
            runtime_state.set_paused(self.cycle_store, station_id, True)
        elif action == 'resume':
            runtime_state.set_paused(self.cycle_store, station_id, False)
        return result

    def status(self, station_id):
        """工位状态；未运行时也回报上线的版本与工单，读不到配置就只回最小状态（接口不因此报错）。"""
        with self.lock:
            runtime = self.runtimes.get(station_id)
        if runtime:
            return runtime.status()
        # 未运行时仍回报工位上线的版本，看板据此显示 Orin 实际使用的版本。
        try:
            station = stations.load(station_id, self.configs)
            return {'state': 'stopped', 'paused': False, 'deploy': station.get('deploy'),
                    'workorder': workorders.current(self.cycle_store, station_id),
                    'operator': workorders.operator(self.cycle_store, station_id)}
        except (KeyError, ValueError, OSError):
            return {'state': 'stopped', 'paused': False}

    def stop_all(self):
        """停机时逐个停掉所有工位运行时（先取快照，避免边迭代边改字典）。

        进程收尾不是操作员停止，所以 persist=False——保留“该工位在跑”的期望状态，
        下次服务启动由 restore 自动拉起，看板进来看到的还是上次的启停 / 暂停态。
        """
        for station_id in list(self.runtimes):
            self.stop(station_id, persist=False)
