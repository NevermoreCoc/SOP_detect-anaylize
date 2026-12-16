# 油箱装配 SOP · AGX Orin 边缘端

本仓库只实现 **Jetson AGX Orin 工位端**：相机取流 → 画面事实 → 识别 → 内核判定 → 轮记录 → 看板与 PC 上报。工序编排、训练、回归、真值修正、工单与模型的下发都来自 PC，不在本仓库。

设计依据：[设计.md](设计.md)。断网时用本地已发布的工艺、绑定、engine、工单照常生产，恢复后补报。

## 目录

```
serve.py          进程入口：python serve.py（转调 edge/main.py）
config/           配置：运行参数、词汇定义、已发布版本、工位指针
  settings.json   运行参数：关键帧间隔、上报心跳/重试/超时、识别算法打分
  atoms.json      动作库（场景无关的动作语义）
  recognition.json 识别原语说明与时序参数
  published/      已发布配置，只增不改（字段与版本历史见该目录 README.md）
    recipes/oil-tank/v6.json
    bindings/oil-tank-station40-reference/v4.json
  stations/station40.json   工位配置（视频源、上线版本指针、轮切分、runtime）
edge/             Orin 工位端，按领域分组
  main.py         应用装配与命令行参数（FastAPI，8780）
  api.py          Orin 接口：工位、轮记录、工单、操作员、模型、控制、SSE/WS/MJPEG
  settings.py     读取 config/settings.json（缺项用默认值，未知参数报错）
  storage.py      platform_data/ 读写
  core/           判定与识别核心
    paths.py      仓库根目录
    config.py     读取已发布工艺／绑定、动作库
    kernel.py     唯一判定内核：前置、数量、返工、间隙、next_steps
    recognition/  画面事实 → 观察
    facts/        取帧检测框、MediaPipe 手、笔头关键点
    run/          离线回放取节点状态、录像登记
  runtime/        取流 → 采样 → 识别 → 内核
    live.py       实时运行时、轮切分、控制指令
    video_source.py 海康 RTSP（GStreamer 硬解）、MVS 工业相机、USB（V4L2）与录像回放源
    mvs_camera.py  海康 USB3 Vision 工业相机（MV-CS050-10UC）的 MVS SDK 封装
    recorder.py   工位录像：按墙钟切段编码存盘，附逐帧时间，供 PC 拉取标注
    events.py     事件总线
  station/        工位生命周期
    stations.py   工位配置与运行时装配
    deploy.py     接收 PC 下发的工艺与绑定（版本只增不改）
    workorders.py 工单与操作员（本地持久化，断网可用）
    models.py     接收 .pt、校验 sha256、本地转 engine
  records/        轮记录与解释
    cycles.py     轮记录、上线记录、关键帧
    judging.py    内核结果 → 轮记录
    explain.py    结果解释
  reporting/      向看板 / PC 上报
    uplink.py     状态、事件、画面、轮记录与关键帧
    protocol.py   上报协议
deploy/orin/      Orin 部署：环境检查、引擎导出、取流探测、systemd
models/           权重（models/pt）与本机生成的 engine（models/engines，不入库）
examples/input/   参考录像（不入库）
tests/            单元测试
platform_data/    运行数据（不入库）
```

## 快速开始

```bash
python3 -m venv --system-site-packages .venv   # 用 JetPack 自带的 OpenCV(GStreamer) 与 TensorRT
. .venv/bin/activate
pip install -r deploy/orin/requirements-edge.txt
python deploy/orin/check_env.py

python deploy/orin/export_engines.py --station station40 --dry-run
python deploy/orin/export_engines.py --station station40

set -a; . /etc/sop-board.env; set +a
python serve.py --host 0.0.0.0 --port 8780 \
  --board-url "$BOARD_PLATFORM_URL" --autostart station40
```

启动参数不必每次敲：`config/settings.json` 的 `server` 分组可以固定 `host`、`port`、`data`、
`configs`、`autostart`、`boardUrl`；命令行给了就覆盖，看板地址还可由环境变量
`BOARD_PLATFORM_URL` 提供。都不写时默认 `127.0.0.1:8780`、数据在 `platform_data/`、不向看板上报。

看板页面不在本仓库：看板端独立部署，通过下面的 MJPEG 与 WebSocket 订阅 Orin 的视频和结构化结果。

详细部署（JetPack、相机、systemd、排查）见 [deploy/orin/README.md](deploy/orin/README.md)。

## PC → Orin 接口

PC 通过 HTTP REST 下发，Orin 落盘后重新校验上线，**断网也继续跑本地版本**。

| 用途 | 接口 | 说明 |
| --- | --- | --- |
| 工艺 + 绑定换型 | `POST /api/edge/stations/<id>/config` | 版本只增不改；同版本不同内容拒绝；可带 `station` 段更新相机源、轮切分等本地配置 |
| 工单 | `POST /api/edge/stations/<id>/workorder` | 工单号、产品、批次、装配顺序；可选绑定工艺/模型版本，必须是本机已发布版本 |
| 操作员 | `POST /api/edge/stations/<id>/operator` | 操作员编号，随轮记录上传 |
| 模型下发 | `POST /api/edge/stations/<id>/models` | `.pt` 的 base64 + sha256；指纹须与绑定登记一致，本机转 engine |
| 转换回执 | `GET /api/edge/stations/<id>/models/conversion` | `queued/running/partial/done/failed`、进度、失败原因 |
| 控制指令 | `POST /api/edge/stations/<id>/control` | `start/pause/resume/reset/skip/capture/clear_cache` |

模型转换在 Orin 本地完成（版本与板卡 TensorRT 对齐）；失败保留旧 engine 并上报原因，绑定里的模型没转完时状态为 `partial`。

每次下发都有反馈：响应带 `message` 摘要（写清上线版本、写入了几个版本文件），服务端记一条日志
（`journalctl -u sop-board` 可查，`EDGE_LOG_LEVEL` 调级别），并通过事件总线推一条事件——
`config_received`、`deploy_changed`、`workorder_activated`、`operator_changed`、`model_received`、
`model_conversion`（转换进度/结果）、`live_action`、`control`。本机 WS/SSE 与看板上报收到同一份事件，
PC 不必轮询；参数不合法或找不到资源时返回 400/404 并记一条 warning。

## Orin → 看板 / PC

- 结构化结果：`WS /api/edge/stations/<id>/ws`（同一事件源另有 SSE `/events`），含 `state`、`step_done`、`issue`、`cycle_closed`（步骤状态、置信度、工单、操作员）、`camera_lost`/`camera_restored`。
- 视频：`preview.jpg` / `.mjpg`（叠加检测框）。
- 上报：状态心跳、事件、画面、轮记录与关键帧（`--board-url`，失败后台重试，不阻塞判定）。
- 录像（PC 拉取）：`GET /api/edge/stations/<id>/recordings?start=&end=` 列出已收尾的段（Unix 秒，按重叠筛选）；`GET .../recordings/<文件名>` 下载 `.mkv`（支持 Range 续传）或 `.frames.csv`。配了 `SOP_EDGE_TOKEN` 时要求 `Authorization: Bearer <令牌>`。

## 运行语义

- 轮切分：第一次识别到工步动作开始；内核判定全部完成时结束；或 120 秒无工步动作按未完成结束。每工位可单独配置。
- 暂停只停采样与判定，取流和预览继续；复位丢弃未结束轮且不写记录；强制跳过按人工观察注入（位置类要指明目标，次数类要填数量），内核的顺序与证据来源限制仍然生效。
- 工单与操作员写入轮记录；没有就是空，不编造。

## 录像（数据飞轮）

工位配置的 `recording` 段设 `enabled: true` 后，实时相机源在识别的同时把画面录下来，供 PC 拉取后抽帧、标注、再训练。没写的字段用推荐缺省值（“标准”档，PC 工位页可改选“省空间”“高清”或自定义）：

```json
"recording": {"enabled": true, "fps": 10, "width": 1224, "bitrateKbps": 4000, "quotaGB": 20, "segmentS": 300}
```

- 10 帧/秒与识别采样同频；宽 1224 是原图 2448×2048 的一半（检测模型输入 640，不损失训练信息）；4 Mbps 约 1.8 GB/小时，20 GB 约存 11 小时。`width: null` 按相机原尺寸录。
- **录像目录不在工位配置里**：由本机 `config/settings.json` 的 `recording.dir` 指定（写到 `<dir>/<工位>/`，留空则用 `platform_data/stations/<工位>/recordings`），PC 下发换型不会覆盖；换盘后改这一项并重启服务。
- 编码在独立线程，跟不上就丢帧计数，不拖慢取流和判定；Jetson 上走 `nvv4l2h264enc` 硬件编码，其他机器用 OpenCV 自带编码（仅调试）。
- 每段是 `<工位>_<开始时间>.mkv`，按墙钟整 `segmentS` 秒对齐切段，旁边的 `.frames.csv` 记逐帧墙钟时间（与轮记录的 `startedAt` 同一基准），`segments.jsonl` 是段索引。
- 总大小超过 `quotaGB` 从最旧的段删起；断电留下的未收尾段在下次启动时补登（`recovered: true`）。
- 只在实时识别运行时录像（暂停时照录）；录像状态在 `/live` 状态的 `source.recording` 里。

## 数据

- 轮记录、复核结论、工单、操作员、模型转换记录、抓拍、关键帧都在 `platform_data/stations/<工位>/`（不入库）。复核由 PC/看板完成，本仓库只保留轮记录与上报。关键帧暂未自动清理。
- 模型权重与 engine 都不入库；engine 只能在构建它的设备/ TensorRT 版本上使用，换设备需重新导出。

## 已知事项

- 现有识别证据多为候选级，也没有“空闲”证据，实时轮多数会判 `review`（待复核）。是否提高证据等级、`max_tolerated_gap_s` 填多少都是业务决定。
- 实时模式 MediaPipe 只在采样帧运行；采样间隔越大，手部结果越粗。
- 尚未在真 Orin + 真海康相机上跑过；`check_env.py` 会报出实际 JetPack 版本与依赖情况。
