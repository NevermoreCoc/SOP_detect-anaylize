"""LiveManager：一个服务进程里所有工位运行时的管理器。"""
import threading
from pathlib import Path

from edge.records.videos import file_sha256
from edge.runtime.events import EventHub
from edge.runtime.station_runtime import StationRuntime
from edge.tools.settings import SETTINGS
from edge.station import runtime_state, stations, workorders


class LiveManager:
    """一个服务进程里所有工位运行时的管理器：启停、重载、转发控制指令、按工位给事件总线。

    模型与引擎的加载发生在各工位自己的运行时线程里，这里只做装配与校验，所以 start()
    很快返回。每个工位只有一个 EventHub，本机 SSE、WebSocket 与看板上报都挂在它上面。
    线程模型：本类不建线程，只持有运行时的引用；lock 只保护 runtimes / hubs 这两个字典。
    """

    def __init__(self, cycle_store, configs, data_root, registry, root, atoms_loader, runtime_factory=None,
                 app_settings=None, board_url=None):
        self.cycle_store, self.configs, self.data_root = cycle_store, configs, data_root
        self.registry, self.root, self.atoms_loader = registry, root, atoms_loader
        self.app_settings = app_settings or SETTINGS
        self.board_url = board_url   # 录像源启动/快进时从看板读取当前回放进度
        self.runtimes, self.hubs, self.lock = {}, {}, threading.Lock()
        self.preview_rotations = {}   # 看板显示偏好：按工位记住预览旋转角度，重启/换型后继续生效
        self.video_standby = None     # 识别不可用时独立推流的组件；运行时启动前先让它释放相机
        self.runtime_factory = runtime_factory or self.default_runtime

    def hub(self, station_id):
        """取（必要时新建）该工位的事件总线；同一个工位永远只有一条总线。"""
        with self.lock:
            return self.hubs.setdefault(station_id, EventHub())

    def default_runtime(self, station, recipe, binding, hub):
        """默认装配：按平台决定推理后端，造 FrameFacts 与取流源，算好引擎指纹。

        Jetson AGX Orin 默认用配置的 cuda + TensorRT engine；不在 Jetson 上时用 models/pt
        的 .pt 权重，device 自动选 cuda（有可用 GPU）或 cpu。
        异常：Jetson 上配置里列的引擎文件不存在时抛 ValueError——engine 只能在构建它的设备上
        用，缺了必须在本机重新导出，不能悄悄降级。
        """
        from edge.facts.extract import FrameFacts
        from edge.recognition.inference import resolve_runtime
        from edge.capture.video_source import open_source
        from edge.reporting.board_playback import BoardPlayback
        settings = stations.runtime(station)
        backend = resolve_runtime(settings)
        engines = backend['engines']
        missing = [p for p in engines.values() if not (Path(self.root) / p).exists()]
        if missing:
            raise ValueError(f'找不到推理引擎文件：{missing}（在本机用 edge/tools/export_engines.py 生成）')
        runtime_settings = {**settings, **backend}
        source = station.get('source') or {}
        client = BoardPlayback(self.board_url) if source.get('kind') == 'file' and self.board_url else None
        video = source.get('video')

        def board_state():
            if client is None:
                return None
            info = client.state(station['id'])
            if info and info.get('kind') == 'replay' and (not video or info.get('video') == video):
                return info
            return None

        def make_source():
            # 真正打开录像源时再取看板进度：模型加载完再对齐，避免加载期间看板继续播放造成滞后
            info = board_state()
            start_s = info.get('positionS') if info else None
            return open_source(station, self.data_root, self.registry, self.root,
                               start_s=start_s, sync=board_state if client else None)

        return StationRuntime(
            station, recipe, binding, self.atoms_loader(), hub=hub, cycle_store=self.cycle_store,
            source_factory=make_source,
            facts_factory=lambda: FrameFacts(binding, backend['device'], engines, self.root),
            engine_fingerprints={m: file_sha256(Path(self.root) / p) for m, p in engines.items()},
            app_settings=self.app_settings, runtime_settings=runtime_settings)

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
        if self.video_standby is not None:
            self.video_standby.stop_station(station_id)
        runtime = self.runtime_factory(station, recipe, binding, self.hub(station_id))
        setter = getattr(runtime, 'set_preview_rotation', None)
        if setter is not None:
            setter(self.preview_rotations.get(station_id, 0))
        if initially_paused:
            runtime.paused = True        # 运行时线程进 loop 前就置位，一就绪就是暂停态
        with self.lock:
            self.runtimes[station_id] = runtime
        if self.video_standby is not None:
            self.video_standby.stop_station(station_id)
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
            runtime = self.runtimes.get(station_id)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        runtime.stop()
        with self.lock:
            if self.runtimes.get(station_id) is runtime:
                self.runtimes.pop(station_id, None)
        if persist:
            runtime_state.set_running(self.cycle_store, station_id, False)
        return {'state': 'stopped'}

    def restore(self, autostart=()):
        """启动时恢复上次的运行时状态：持久化说要跑的工位拉起来，暂停位也复原。

        参数：autostart 是 .env 的默认启动项（命令行 / 配置），只在该工位从没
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

    def set_preview_rotation(self, station_id, rotation):
        """记住看板显示偏好里的预览旋转角度，并转给正在运行的工位；没运行就等下次启动生效。"""
        if type(rotation) is not int or rotation not in (0, 90, 180, 270):
            return
        with self.lock:
            self.preview_rotations[station_id] = rotation
            runtime = self.runtimes.get(station_id)
        setter = getattr(runtime, 'set_preview_rotation', None)
        if setter is not None:
            setter(rotation)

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

    def watchdog_health(self, max_stall_s=60.0):
        """给 systemd 看门狗检查全部在跑工位的进展，全部正常才返回 (True, 'ok')。"""
        with self.lock:
            items = list(self.runtimes.values())
        for runtime in items:
            ok, reason = runtime.check_progress(max_stall_s=max_stall_s)
            if not ok:
                return False, reason
        return True, 'ok'
