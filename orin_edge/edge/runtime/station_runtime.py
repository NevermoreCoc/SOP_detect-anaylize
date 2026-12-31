"""单个工位的实时运行实例：取流 → 采样 → 识别 → 内核 → 轮记录。"""
import collections
import datetime
import logging
import threading
import time
import traceback

from edge.records import cycles
from edge.records.view import node_observations
from edge.recognition.sights import NOTES
from edge.runtime import keyframes
from edge.runtime.preview import (PreviewWorker, ROTATIONS, draw_keyframe, draw_preview, keyframe_jpeg, labelled_boxes,
                                  rotate_preview, small_jpeg)
from edge.runtime.tracker import EPS, CycleTracker, recognition_observer
from edge.tools.settings import SETTINGS
from edge.station import stations, workorders
from edge.tools.storage import now

log = logging.getLogger('edge.runtime.station_runtime')
LOW_RATE_RATIO = 0.6
LOW_RATE_REPEAT_S = 60.0
KEYFRAME_RESEND_S = 2.0   # 同一步重新挑出的帧与已上传的相差超过这么多秒才重传
KEYFRAME_RESEND_SCORE = 0.5   # 整批作业：新挑出的帧分数高出这么多才换掉已上传的，免得屏上的图来回跳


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
    观察器，None 时按本工位绑定现造；preview/keyframe 出图函数，keyframe 为 None 时按工艺选图的大小；clock 单调时钟；
    engine_fingerprints 引擎指纹（写进轮记录便于追溯）；app_settings 进程级运行参数。
    异常：初始化阶段的问题（缺引擎、绑定不符）在 run 里捕获并记到 state/error，由看板展示，
    服务本身继续运行。
    """

    def __init__(self, station, recipe, binding, atoms, source_factory, facts_factory, cycle_store, hub,
                 observe=None, preview=draw_preview, keyframe=None, clock=time.monotonic, engine_fingerprints=None,
                 app_settings=None, runtime_settings=None):
        self.station, self.recipe, self.binding, self.atoms = station, recipe, binding, atoms
        self.settings = runtime_settings or stations.runtime(station)
        # 看板显示当前识别设备：NPU=Jetson AGX Orin，GPU=CUDA，CPU=处理器
        self.accelerator = self.settings.get('accelerator') or (
            'NPU' if self.settings.get('engines') else ('GPU' if self.settings.get('device') != 'cpu' else 'CPU'))
        self.app_settings = app_settings or SETTINGS
        self.source_factory, self.facts_factory = source_factory, facts_factory
        self.cycle_store, self.hub, self.observe = cycle_store, hub, observe
        # 整批作业按逐帧所见挑关键帧（见 runtime/keyframes.py 的 choose），存大图；其余工艺仍存小图、取观察中点
        self.by_sights = bool(binding.get('toolActions'))
        self.keyframe = keyframe or (keyframe_jpeg if self.by_sights else small_jpeg)
        self.preview, self.clock = preview, clock
        self.engine_fingerprints = engine_fingerprints or {}
        self.source_id = stations.source_id(station, binding)
        self.state, self.error, self.source, self.tracker = 'starting', None, None, None
        self.stop_event, self.thread = threading.Event(), None
        self.processed, self.rate, self.lag, self.last_cycle = 0, None, None, None
        self.ring = collections.deque()   # 内存里的关键帧环：(流内秒数, JPEG)，只保留回看窗口内的
        self.pending = []
        self.sent_cycle, self.sent_keyframes = None, {}   # 本轮已实时上传的关键帧：{节点键: 帧时间；整批作业为分数}
        self.thinned_to, self.frame_width = None, None    # 关键帧环已精简到的时刻；原始画面宽
        self.preview_worker = None
        self.preview_rotation = 0    # 看板显示偏好：预览先旋转再画框，标签保持正向
        self.paused = False
        self.last_frame = None       # 最近一帧采样帧，抓拍指令就存它
        self.ctrl_lock = threading.Lock()   # 控制指令线程与采样判定线程之间的互斥
        self.source_state = None     # 记住上一次的相机状态，状态变化才发 camera_lost/restored 事件
        self._low_rate, self._last_low_rate_warn, self.low_rate_repeat_s = False, -1e9, LOW_RATE_REPEAT_S
        self.last_progress = self.clock()

    def _check_sampling_rate(self, rate, expected):
        """采样速率明显低于设定值时限频记 warning；恢复正常后记 info。相机断线期间不误报。"""
        if expected is None or expected <= 0 or rate is None:
            return
        if getattr(self.source, 'state', 'streaming') not in ('streaming', None):
            return
        now = self.clock()
        if rate < expected * LOW_RATE_RATIO:
            if not self._low_rate or now - self._last_low_rate_warn >= self.low_rate_repeat_s:
                log.warning('工位 %s 采样率明显低于设定值：实际 %.2f 帧/秒，设定 %.2f 帧/秒',
                            self.station['id'], rate, expected)
                self._last_low_rate_warn = now
            self._low_rate = True
        elif self._low_rate:
            log.info('工位 %s 采样率恢复正常：实际 %.2f 帧/秒（设定 %.2f 帧/秒）',
                     self.station['id'], rate, expected)
            self._low_rate = False

    def set_preview_rotation(self, rotation):
        """设置实时预览旋转角度（0/90/180/270 顺时针）；先转画面再画框，标签不会跟着转。"""
        if type(rotation) is not int or rotation not in ROTATIONS:
            raise ValueError(f'预览旋转角度只能是 {ROTATIONS} 之一')
        if rotation != self.preview_rotation:
            self.preview_rotation = rotation
            log.info('工位 %s 预览旋转角度改为 %s°', self.station['id'], rotation)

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
                # 在锁内发：否则采样线程可能抢先开出新一轮，看板会先收到新轮开始、再收到旧轮作废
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
        return {'file': f'captures/{name}', 'at': now(), 'sourceTimeS': t}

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
                'recordSource': self.record_source(), 'deploy': self.station['deploy'],
                'accelerator': self.accelerator, 'previewRotation': self.preview_rotation}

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
        """工位线程主体：先开视频源并起预览，再加载模型、建 CycleTracker、进采样判定循环，最后收尾。

        先起预览再加载模型：模型加载（CPU 上可能十几秒）期间看板仍能持续看到实时画面，
        识别就绪后同一路预览自然带上检测框，不会出现“先显示视频、后起识别就黑屏/卡住”。
        失败不抛出到线程外——错误记进 state/error 交给看板，服务继续跑其它工位；
        finally 里一定会停预览线程、关视频源、关事实提取（释放推理会话与显存）。
        """
        facts = None
        try:
            self.state = 'loading'
            self.last_progress = self.clock()
            self.source = self.source_factory()
            self.last_progress = self.clock()
            if self.observe is None:
                # 实时相机刚打开时 size 还是 None（首帧未到）；传取值函数，判定时再取真实尺寸
                self.observe = recognition_observer(self.recipe, self.binding, self.source_id,
                                                    lambda: self.source.size,
                                                    self.station.get('developmentTrust', ()))
            self.tracker = CycleTracker(self.recipe, self.binding, self.atoms, self.source_id, self.station['cycle'],
                                        self.observe, settings=self.app_settings)
            if hasattr(self.source, 'latest') and getattr(self.source, 'realtime', True):
                self.preview_worker = PreviewWorker(self)
                self.preview_worker.start()
            facts = self.facts_factory()       # 模型与推理会话在这里加载；加载期间预览线程照常出画面
            self.last_progress = self.clock()
            self.state = 'running'
            self.loop(facts)
            if self.tracker.state == 'running':
                # 人工停机时还没结束的轮不算结果，所以不写记录，只发事件告诉看板它被作废了
                self.hub.publish({'type': 'cycle_discarded', 'station': self.station['id'], 'start': self.tracker.start})
            self.state = 'stopped'
        except Exception as error:   # 错误显示在看板上，服务本身不停
            self.state, self.error = 'error', f'{type(error).__name__}: {error}'
            log.error('工位 %s 运行时异常退出：%s', self.station['id'], self.error)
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
            self.last_progress = self.clock()
            if self.paused:             # 操作员按了暂停：取流继续，但不攒任何事实
                self.stop_event.wait(0.05)
                continue
            got = self.source.frame_at_or_after(next_t, timeout=1.0,
                                                frame_min=next_frame if frame_every else None)
            self.last_progress = self.clock()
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
                boxes = labelled_boxes(records, self.binding, self.recipe.get('objects', {}), self.focus())
                shown, boxes = rotate_preview(frame, boxes, self.preview_rotation)
                data = self.preview(shown, boxes, self.settings['previewWidth'])
                if data:
                    self.hub.put_jpeg(data)
                last_preview = t
            if t - last_key >= self.app_settings['live']['keyframeEveryS']:
                # 关键帧给人看，和预览一样按看板设置的角度转正；整批作业要先画框，挑中后再转
                self.frame_width = frame.shape[1] if self.by_sights else None
                data = self.keyframe(frame if self.by_sights else rotate_preview(frame, [], self.preview_rotation)[0])
                if data:
                    with self.ctrl_lock:   # 控制指令线程（跳过、清缓存）也会读写这个环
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
                self._check_sampling_rate(self.rate, None if frame_every else 1.0 / interval)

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
        """推进一拍：让 tracker 判定、把事件发到总线、上传新关键帧或把结束的轮写盘上报，最后裁剪关键帧环。

        调用方必须持有 ctrl_lock（控制指令也会直接调它）。关键帧环只保留回看窗口内的帧，
        太老的帧既不会被 save_keyframes 用到，也白占内存。
        """
        events, closed = self.tracker.step(t)
        for event in events:
            self.hub.publish({**event, 'station': self.station['id']})
        if closed:
            self.publish_closed(self.write(closed))
        elif self.tracker.state == 'running':
            self.push_keyframes()
        keep_from = (self.tracker.start if self.tracker.state == 'running' else t) \
            - self.app_settings['live']['idleLookbackS']
        while self.ring and self.ring[0][0] < keep_from:
            self.ring.popleft()
        if self.by_sights and self.tracker.state == 'running':
            self.thin_ring(t - self.app_settings['live']['idleLookbackS'])

    def thin_ring(self, before):
        """整批作业一轮几十分钟：回看窗口以外的画面只留每段作业里最好的几张，按整格推进，不反复算。"""
        if self.thinned_to is not None and self.thinned_to > before:
            self.thinned_to = None      # 录像回放跳回了前面
        start = self.tracker.start if self.thinned_to is None else max(self.thinned_to, self.tracker.start)
        end = before // keyframes.BUCKET_S * keyframes.BUCKET_S
        if end <= start:
            return
        keep = keyframes.worth_keeping([t for t, _ in self.ring], self.tracker.observe.sights(), start, end,
                                       self.binding['toolActions']['frameWidth'])
        self.ring = collections.deque((t, data) for t, data in self.ring if not start <= t < end or t in keep)
        self.thinned_to = end

    def choose_keyframe(self, node, observations):
        """整批作业：给一步挑最能说明“正在作业”的一帧，见 keyframes.choose；没有合适的返回 None。"""
        groups = self.tracker.observe.sights(node['check'], node['target'])
        return keyframes.choose(self.ring, groups, observations, self.binding['toolActions']['frameWidth'])

    def finish_keyframe(self, node, chosen):
        """把挑中的帧转正、框出工具与目标摞；不是正常作业画面的写明原因。返回 JPEG，出图失败返回 None。"""
        sight, boxes = chosen['sight'], []
        if sight:
            objects = self.recipe.get('objects', {})
            name = next((objects.get(k, k) for k, spec in self.binding.get('objects', {}).items()
                         if sight['name'] in spec.get('classes', ())), '工具')
            target = self.binding.get('targetNames', {}).get(node['target'], node['target'])
            boxes = [(sight['stackBox'], target), (sight['box'], name)]
        return draw_keyframe(chosen['data'], boxes, self.frame_width, self.preview_rotation, NOTES[chosen['level']])

    def push_keyframes(self):
        """把本轮已经做到的步骤的关键帧交给总线实时上传，看板不用等一轮结束就能看到。

        只看内核结果：有进度，或展示状态是已完成、未完成、需确认，并且有归到这一步的观察才传；
        只有零星候选证据的待执行步骤不传。同一步只传一次，观察变长后挑到更合适的帧才重传；
        整批作业比的是分数，明显更好才换。
        轮结束时仍由 save_keyframes 随轮记录存一份，那一份才是正式证据。
        """
        tracker = self.tracker
        if self.sent_cycle != tracker.cycle_key:
            self.sent_cycle, self.sent_keyframes = tracker.cycle_key, {}
        for node, state in zip(tracker.last_view['nodes'], tracker.snapshot['nodes']):
            progress = state['progress']
            if not (progress and progress[0] > 0) and state['field'] not in ('done', 'failed', 'confirm'):
                continue
            mine = node_observations(node, tracker.last_view)
            if self.by_sights:
                key, chosen = keyframes.node_key(node), self.choose_keyframe(node, mine)
                if chosen and chosen['score'] >= self.sent_keyframes.get(key, -1e9) + KEYFRAME_RESEND_SCORE:
                    data = self.finish_keyframe(node, chosen)
                    if data:
                        self.sent_keyframes[key] = chosen['score']
                        self.hub.put_keyframe({'cycle': tracker.cycle_key, 'file': keyframes.file_name(key),
                                               't': chosen['t'], 'data': data})
                continue
            first = next(iter(mine), None)
            picked = first and keyframes.pick(self.ring, first)
            if not picked:
                continue
            t, data = picked
            key = keyframes.node_key(node)
            sent = self.sent_keyframes.get(key)
            if sent is not None:
                mid = (first['start_s'] + first['end_s']) / 2
                # 清缓存后环里只剩更远的帧，不能拿它换掉已经传过的
                if abs(t - sent) <= KEYFRAME_RESEND_S or abs(t - mid) >= abs(sent - mid):
                    continue
            self.sent_keyframes[key] = t
            self.hub.put_keyframe({'cycle': tracker.cycle_key, 'file': keyframes.file_name(key), 't': t, 'data': data})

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

    def check_progress(self, max_stall_s=60.0, load_grace_s=120.0):
        """给看门狗检查：采样线程与取流线程是否在规定时间内有进展。

        相机断线重连时 CameraSource 照常刷新 last_progress，不会误判卡死。
        """
        sid = self.station['id']
        if self.state in ('starting', 'loading', 'running') and self.thread is not None and not self.thread.is_alive():
            if not self.stop_event.is_set():
                return False, f'工位 {sid} 运行时线程已退出'
        if self.state in ('loading', 'running'):
            limit = load_grace_s if self.state == 'loading' else max_stall_s
            stalled = self.clock() - self.last_progress
            if stalled > limit:
                return False, f'工位 {sid} 线程超过 {limit:.0f}s 无进展（状态：{self.state}）'
        source = self.source
        if source is not None and hasattr(source, 'last_progress'):
            thread = getattr(source, 'thread', None)
            if thread is not None and not thread.is_alive() and not getattr(source, 'stop_event').is_set():
                return False, f'工位 {sid} 取流线程已退出'
            if self.clock() - source.last_progress > max_stall_s:
                return False, f'工位 {sid} 取流线程超过 {max_stall_s:.0f}s 无进展'
        return True, 'ok'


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
        """给有观察的每个节点存一张证据帧；挑哪一帧、怎么命名见 edge/runtime/keyframes.py。

        返回：{节点键: {'file': 文件名, 't': 帧时间}}；整批作业另带 level（见 recognition/sights.py 的 NOTES）。
        """
        if not self.ring:
            return {}
        by_id = {o['id']: o for o in closed['judgment']['observations']}
        folder = self.cycle_store.keyframe_dir(self.station['id'], cycle_id)
        saved = {}
        for node in closed['judgment']['nodes']:
            mine, extra = [by_id[o] for o in node['observations'] if o in by_id], {}
            if self.by_sights:
                chosen = self.choose_keyframe(node, mine)
                data = chosen and self.finish_keyframe(node, chosen)
                picked = data and (chosen['t'], data)
                extra = {'level': chosen['level']} if picked else {}
            else:
                picked = mine and keyframes.pick(self.ring, mine[0])
            if not picked:
                continue
            t, data = picked
            key = keyframes.node_key(node)
            name = keyframes.file_name(key)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
            saved[key] = {'file': name, 't': t, **extra}
        return saved
