# 油箱装配 SOP · Orin 工位端（orin_edge）

本仓库只做 Jetson AGX Orin 工位端：相机取流 → 提取画面事实 → 识别 → 判定 → 生成轮记录 → 上报看板和 PC。工艺编排、训练、回归、发布、工单和模型下发都在 PC 端完成，不要在这里补 PC 功能。

断网时使用本地已发布的配置、模型、工单照常生产，联网后补报。

参考文档：设计说明见 `../设计.md`；部署见 `deploy/orin/README.md`；配置约定见 `config/README.md`；已发布版本字段见 `config/pushed/published/README.md`；整批工具动作识别见 `工具动作识别接入说明.md`。

## 启动与常用命令

入口是 `serve.py`，内部用 `uvicorn.run` 启动，并设置 `timeout_graceful_shutdown=3`（SSE/MJPEG/WebSocket 长连接时 Ctrl+C 最多等 3 秒退出）。

`video_serve.py` 是独立视频推流入口（对应 `sop-orin-video.service`）：与 `serve.py` 分开运行，识别服务未启动、退出、停止或出错时仍按相机源向看板推送原始画面；识别服务正常运行时自动释放相机。只启动 `serve.py` 时该兜底推流不会运行，现场需同时启用两个服务或分别启动两个进程。

```bash
# 安装依赖（Jetson 上先装 JetPack 自带的 OpenCV/TensorRT）
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
pip install -r requirements.txt
python deploy/orin/check_env.py

# 导出 TensorRT engine（在 Orin 上执行）
python edge/tools/export_engines.py --station station40 --dry-run
python edge/tools/export_engines.py --station station40

# 启动边缘服务
python serve.py --host 0.0.0.0 --port 8780 --autostart station40
python serve.py --host 0.0.0.0 --port 8780 --board-url http://<看板地址>:8766 --autostart station40
# 另开进程/服务运行独立视频推流（识别服务不可用时看板仍能看到相机画面）
python video_serve.py --edge-url http://127.0.0.1:8780

# 单元测试
python -m unittest discover -s tests
```

启动参数可以不每次手写，放到 `config/local/.env`，例如 `SERVER_HOST=0.0.0.0`、`SERVER_PORT=8780`、`SERVER_BOARD_URL=http://127.0.0.1:8766`、`SERVER_AUTOSTART=station40`。命令行优先级更高；看板地址也支持环境变量 `BOARD_PLATFORM_URL`。

## 推理平台与模型

- **Jetson AGX Orin**：使用工位配置的 `device`（默认 `cuda:0`）和 `engines` 里的 TensorRT engine，状态里上报 `accelerator: "NPU"`。
- **非 Jetson 机器**：清空 `engines`，改用 `models/pt/` 里的 `.pt` 权重；配置 `device=cpu` 时用 CPU，配置 CUDA/GPU 且本机有 CUDA 时用 GPU，否则自动退回 CPU。
- 运行时状态会带上 `accelerator`（`CPU` / `GPU` / `NPU`），看板工位屏显示“识别设备”。
- 绑定里登记的权重路径找不到时，会按 sha256 在 `models/pt/` 下查找对应权重。
- MediaPipe 优先使用 Tasks API，并通过读取 `.task` 字节传入，避免 Windows 中文路径打不开资源的问题；只有缺少 Tasks API 时才退回旧 solutions。

## 目录与代码地图

```
serve.py          进程入口：解析参数并调用 edge/main.py 装配应用
requirements.txt  Python 依赖（运行与单测；Jetson 专属依赖见文件内说明）
config/
  README.md       两类配置的约定
  pushed/         PC 端下发/维护，本机不允许手工修改
    published/    已发布工艺与绑定，版本只增不改
    stations/     工位配置（视频源、上线版本、轮切分、runtime、录像）
    vocabulary.json     共用词表：动作库 + 识别原语
    video_registry.json 已登记录像（指纹、位置、来源、用途），本机只读
  local/
    .env          本机启动/运行参数与相机凭据、SOP_EDGE_TOKEN（KEY=VALUE），可人工调整
edge/
  main.py         应用装配、启动参数合并
  capture/        相机取流
    video_source.py 海康 RTSP、MVS 工业相机、USB 相机、录像回放
    mvs_camera.py 海康 MVS SDK 封装
    recorder.py   工位录像（按时间切段，记录逐帧时间）
  facts/          提取画面事实：取帧、检测框、MediaPipe 手、笔头关键点
    extract.py    逐帧提取画面事实
    hands.py      手部几何事实
    mediapipe_hands.py MediaPipe 手部关键点
    pen.py        笔头关键点
    postprocess.py 检测框后处理
  recognition/    识别：画面事实 → 观察
    engine.py     逐帧识别入口
    primitives.py 识别原语
    alignment.py  顺序对齐
    stacks.py     油箱摞跟踪与批次起止
    tool_actions.py 工具动作识别：哪个工具、哪一摞、起止时刻
    work_steps.py 作业段对应到检查项，产出内核观察
    sights.py     逐帧所见的评级与打分，供整批作业挑关键帧
    batch_actions.py 整批识别：串起上面三项，实时与离线共用；工位绑定有 toolActions 段时启用
    inference.py  选择推理设备：Jetson 用 engine，其他机器用 .pt
  judging/        判定
    kernel.py     唯一判定内核入口（对外导出）
    models.py     计划、步骤、观察等数据结构
    validate.py   计划自洽性校验
    interval.py   观察裁剪、区间运算与发生合并
    evidence.py   完成证据、要求时刻与步骤归属
    evaluate.py   一轮判定主流程
    compile.py    工艺／绑定编译与校验
  records/        生成轮记录
    cycles.py     轮记录、关键帧
    judging.py    判定结果转轮记录
    explain.py    结果解释
    view.py       运行视图（按时间展开内核判定）
    videos.py     录像登记与文件指纹
  reporting/      上报看板和 PC
    uplink.py     向看板和 PC 上报；每个工位五条线程：心跳、事件、轮记录、预览、实时关键帧
    standby_video.py  识别未运行时独立推相机原始实时画面给看板
    board_playback.py 读取看板录像回放进度，录像识别从看板当前位置开始并跟随快进
    protocol.py   上报协议
  runtime/        实时运行时编排
    live.py       对外入口（导出 LiveManager、StationRuntime、CycleTracker 等）
    manager.py    LiveManager：多工位运行时管理与控制
    station_runtime.py StationRuntime：单工位取流、采样、判定、落盘
    tracker.py    recognition_observer 与 CycleTracker 轮切分
    keyframes.py  关键帧挑选规则（节点键、文件名、取哪一帧），实时上传与轮记录共用
    preview.py    预览绘制与 PreviewWorker
    watchdog.py   看门狗
    events.py     事件总线
  station/
    stations.py   工位配置与运行时装配
    deploy.py     接收 PC 下发的工艺与绑定
    workorders.py 工单与操作员
    models.py     接收 .pt、校验 sha256、本地转 engine
  tools/          共享基础与工具脚本
    paths.py      仓库根与数据目录
    config.py     读取已发布配置与词表
    settings.py   读取本机 .env（解析 KEY=VALUE、补默认值、校验）
    storage.py    platform_data/ 读写
    api.py        Orin HTTP/SSE/WebSocket/MJPEG 接口
    export_engines.py 导出 TensorRT engine
    replay_actions.py 离线回放油箱摞跟踪与工具动作，对照人工时间线
    prepare_trial.py 用草稿生成整批试跑配置，在本机看板上看效果
    apply_update.py / push_update.py 远程更新与回滚
    backup_orin.py 整机备份
    harden_system.sh 系统加固
deploy/orin/      环境检查（check_env.py）与取流验证（probe_stream.py）
models/           权重（models/pt）与本机 engine（models/engines，不入库）
examples/input/   参考录像（不入库）
tests/            单元测试
platform_data/    运行数据（不入库）
```

## 接口

### PC → Orin

| 用途 | 接口 | 说明 |
| --- | --- | --- |
| 工艺 + 绑定换型 | `POST /api/edge/stations/<id>/config` | 版本只增不改；同版本不同内容拒绝；可带工位模板更新本地配置 |
| 工单 | `POST /api/edge/stations/<id>/workorder` | 工单号、产品、批次、装配顺序；可绑定本机已有版本 |
| 操作员 | `POST /api/edge/stations/<id>/operator` | 操作员编号，随轮记录上报 |
| 模型下发 | `POST /api/edge/stations/<id>/models` | `.pt` 的 base64 + sha256，本机校验后转 engine |
| 转换进度 | `GET /api/edge/stations/<id>/models/conversion` | 查看排队、转换中、完成或失败 |
| 控制 | `POST /api/edge/stations/<id>/control` | `start/pause/resume/reset/skip/capture/clear_cache` |

下发结果会写日志、返回 `message` 摘要，并推送对应事件（如 `config_received`、`deploy_changed`、`workorder_activated`、`model_conversion`）。

### Orin → 看板 / PC / 本地

- 状态、事件、画面、轮记录、关键帧：上报到看板（由 `--board-url` / `config/local/.env` 的 `SERVER_BOARD_URL` / 环境变量 `BOARD_PLATFORM_URL` 指定）。
- 问题事件：`{type: "issue", issue: <问题类型>, label, target_id, message, t}`。`type` 固定，问题类型放 `issue`；轮进行中“还没做到”的步骤（`missing_step`、`incomplete_requirement`）不发事件。
- 轮标识 `cycleKey`：`<随机串>-<轮序号>`，放在 `cycle_started`、`state` 事件和状态里的 `cycle.cycleKey`；轮之间为 `null`。随机串在每次启动实时识别时重新生成，因为轮序号会从 1 重来。它不是轮记录的 `id`。
- 实时关键帧：轮进行中每做到一步就上传一张，`POST /api/edge/stations/<工位>/live/<cycleKey>/keyframes/<文件名>?t=<流内秒数>`，正文是 JPEG。
  - 文件名是节点键（`check` 或 `check@target`）把 `@` 换成 `__` 再加 `.jpg`，与轮记录的关键帧同名。
  - 挑哪一帧：整批作业（绑定有 toolActions 段）在这一步的所有作业段里，挑手里的工具贴着目标摞、停得稳、检测可信的一帧，存最宽 1224 的大图并框出工具与目标摞；涂漆以漆笔贴着油箱为准。选不到时降级，图上写明“未拍到漆笔／仅拍到蘸漆／目标被遮挡／未拍到工具”，轮记录里记 `level`。每步只出 1 张。其余工艺仍取首个观察的中点、存 480 宽小图。
  - 整批作业的帧环：回看窗口以外，每个工具每一摞每 5 秒只留最好的一张。
  - 同一步只传一次，重新挑出的帧相差超过 2 秒才重传（整批作业改为分数明显更高才重传）；只有候选证据的待执行步骤不传；与收轮同一拍完成的步骤只随轮记录上传。
  - 每张最多发 10 次；换轮或轮结束时清掉没发完的；看板返回 404 或 405（旧版看板没有这个接口）时本轮不再发。轮记录仍会带全部关键帧，那一份才是正式证据。
- 实时结果：`GET /api/edge/stations/<id>/live`、`GET /api/edge/stations/<id>/events`（SSE）、`WS /api/edge/stations/<id>/ws`、`GET .../preview.jpg`、`.../preview.mjpg`。
- 预览旋转：看板在状态心跳响应里带回 `display.rotation`（0/90/180/270），Orin 先按该角度旋转画面、换算检测框坐标，再画框和标签，标签保持正向；状态里上报 `previewRotation` 表示当前已应用的旋转角度。关键帧存下时按同一角度转正；识别用的帧和抓拍不转。
- 录像识别同步：file 源启动时读取看板 `/api/board/stations/<工位>/playback`，从看板当前回放位置起播，不会重头开始；识别中每 0.5 秒跟随看板进度，看板快进/跳转（version 变化）时跳到同一位置。看板不可达时退回 `source.startS`。
- 控制：`POST .../live/start`、`.../live/stop`、`.../live/reload`、`.../cycle`、`.../control`。
- 版本：`GET /api/edge/version` 返回当前运行代码的提交号和部署时间。
- 录像拉取：`GET /api/edge/stations/<id>/recordings` 列出录像段，`GET .../recordings/<文件名>` 下载 `.mkv` 或 `.frames.csv`。

## 配置与模型生命周期

- 配置分两类（详见 `config/README.md`）：
  - `config/pushed/`：PC 端下发或维护，本机不允许手工改；要改就在 PC 改完重新下发。
  - `config/local/.env`：本机启动和运行参数，以及相机账号（`HIK_*_USER`/`HIK_*_PASSWORD`）与 `SOP_EDGE_TOKEN`，可以人工调整，重启服务生效。systemd 用 `EnvironmentFile` 把整份文件注入环境，`settings` 解析时跳过凭据键；含密码与令牌，现场 `chmod 600` 且服务账号可读，不要提交真实凭据。
- `.env` 每行一个 `KEY=VALUE`，键名是「分组_参数」大写（如 `SERVER_HOST`、`SERVER_PORT`、`SERVER_BOARD_URL`、`RECORDING_DIR`、`LIVE_KEYFRAME_EVERY_S`），列表用逗号分隔（如 `SERVER_AUTOSTART=station40`）；`#` 开头为注释，值可用引号包住。
- 只写要覆盖默认值的项；全部键名、默认值和说明见 `edge/tools/settings.py` 的 `DEFAULTS` / `ENV_KEYS`。未知参数、重复键或类型不对会在启动时报错。
- 业务判据（检查项、区域、证据等级、标准耗时等）只在 `config/pushed/published/recipes` 和 `config/pushed/vocabulary.json`，不要放到 `.env`。
- 已发布版本 `vN.json` 只增不改；模型按 sha256 查找；engine 只能在本机或同 TensorRT 版本上使用，换设备要重新导出。
- 模型下发前先下发引用它的绑定；Orin 本机转 engine，失败保留旧 engine，转换完成前状态为 `partial`。
- 代码更新用 `edge/tools/push_update.py` 发布已提交代码；不要直接改 Orin 上的文件。

## 运行规则与业务约定

- 轮切分：第一次识别到工步动作开始；判定全部完成结束；或 120 秒无动作按未完成结束。
- 整批作业（绑定有 toolActions 段）：油箱上台即开始，全部搬走才结束（batch_end）；每道工序按摞拆成节点显示。
- 暂停只停采样和判定，取流和预览继续；复位丢弃未结束轮且不写记录；强制跳过按人工观察注入（位置类要指定目标，次数类要填数量），内核仍会检查顺序和证据来源。
- 工单和操作员写入轮记录，没有就留空，不编造。
- 早于前置的操作之后有效重做，算返工，不算顺序异常；前置可能发生在未观测时段，判待复核。
- `max_tolerated_gap_s` 留空表示任何未观测间隙都待复核，具体填多少由负责人决定。
- 扭矩确认不是完成条件。
- 数量按“单次观察明确完成的累计数”，多个片段不相加；同一动作同一目标的重叠证据合并为一次，来源冲突转复核。
- 蘸漆要求笔框“外 → 内 → 外”一次完整过程，不设停留秒数；笔尾戳罐不算蘸漆。
- 接头 A/B：靠近油位指示器的是 A；只有指示器和两个接头同帧可见才能定身份。
- 指示器标记只认人工确认；MediaPipe 左右标签在未镜像视频上是反的，不要用来判断。
- 合规率按轮统计，任一步失败该轮即 NG；人工复核优先；待复核不进分母（统计在看板端）。
- 标准耗时目前没有数据，不能编造。

待负责人确认的事项：11-23 草稿是否发布、`max_tolerated_gap_s` 填多少、时序机制在哪些检查项开启、接头 A/B 身份规则、是否需要条件分支或返工循环、第二条验收录像来源、相机接口选 RTSP 还是 USB3 工业相机。

## 录像

工位配置的 `recording` 段设 `enabled: true` 后，实时相机源在识别同时录像，供 PC 拉取后标注训练。默认“标准”档：10 帧/秒、宽 1224、4 Mbps、配额 20 GB、每段 300 秒；`width: null` 按相机原尺寸录。

- 录像根目录由本机 `config/local/.env` 的 `RECORDING_DIR` 指定（实际写到 `<dir>/<工位>/`），留空则写到 `platform_data/stations/<工位>/recordings`；PC 下发不会覆盖这个本机路径。
- 编码在独立线程，跟不上会丢帧计数，不阻塞取流和判定；Jetson 优先用硬件编码。
- 每段生成 `.mkv` 和 `.frames.csv`（记录每帧墙钟时间），`segments.jsonl` 是段索引；超过配额从最旧段开始删。
- 只在实时识别运行时录像（暂停时照录）；录像状态在 `/live` 的 `source.recording` 中。

## 数据与已知问题

- 轮记录、复核结果、工单、操作员、模型转换记录、抓拍、关键帧都在 `platform_data/stations/<工位>/`（不入库）。
- 模型权重和 engine 不入库；关键帧暂未自动清理。
- 现有识别证据多为候选级，也没有“空闲”证据，实时轮多数会判待复核。
- 尚未在真 Orin + 真海康相机上完整验证；`check_env.py` 会输出实际 JetPack 和依赖情况。
- OpenCV 跳帧不可靠，HEVC 录像要从头顺序解码；浏览器不能直接播 HEVC 原片。
- 模型按 sha256 找文件，不要按路径找；动作编号 13/14（倒酒精/蘸漆）和物体编号 13/14（罐/笔）是两套编号，模型标签 0 是背景。

## 工作约定

- 业务标签、阈值、区域、判据、合规口径和是否发布由负责人决定，不要自行编值。
- 判定只在 `edge/judging/kernel.py`，其他模块只读内核结果。
- 不删改原始录像和 `config/pushed/video_registry.json` 的登记。
- 新模块配单元测试；不需要视觉的逻辑与 cv2/mediapipe/ultralytics 分开导入。
- 行尾 LF；提交信息用中文；只做当前需求需要的变更，不擅自提交 Git。
