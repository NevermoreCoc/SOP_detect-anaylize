# AGENTS.md：本仓库的工作规则

本仓库**只实现 Jetson AGX Orin 工位端**：相机取流 → 画面事实 → 识别 → 内核判定 → 轮记录 → 看板 / PC 上报。工序编排、训练、回归、真值、发布都在 PC，不在本仓库；不要在这里补 PC 功能。

设计依据：[设计.md](设计.md)。目录与接口：[README.md](README.md)。部署：[deploy/orin/README.md](deploy/orin/README.md)。

## 0. 角色与边界

- 业务定义（标签含义、阈值、区域位置、判据、合规口径、是否发布）由总体把控人决定。**停下来问，不要自己编值。**
- Orin 单机完成采集、推理和判定，**断网可独立运行**；PC 只做编排、换型、下发和汇总上报。
- 训练、真值标注、回归集、演示渲染不在本仓库；出现这类代码或第二套判定实现，要指出来。

## 1. 必须遵守

- **先说计划再改**。动手前讲清改什么、为什么。
- **每个新模块配单元测试**；不需要视觉的逻辑与 cv2 / mediapipe / ultralytics 分开（这些库只在用到时导入）。
- **不编造数据**：没给的值（标准耗时、扭矩范围、阈值）留空；测试夹具必须在说明里标明是合成输入。
- **判定只在 `edge/core/kernel.py`**。看板、运行时、上报都只读内核结果。Python 是唯一内核。
- **不删、不改原始视频**（`examples/input/`）和 `data/` 下的历史登记。
- 行尾 LF；写文件用 `newline='\n'` 或 `write_bytes`。
- 提交信息用中文，一个工作项一次提交；提交前跑全部测试。
- 改内核或换模型前，先看清对判定结果的影响（回归对比在 PC 工程端做）。

## 2. 环境与常用命令

Linux（JetPack 6 / Python 3.10；本机调试环境为 Python 3.8，代码需兼容 3.8）。

```bash
python -m unittest discover -s tests          # 全量单测，约 6 秒

# 边缘服务（看板 + 实时识别）；启动参数可写进 config/settings.json 的 server 分组
python serve.py --host 0.0.0.0 --port 8780 --autostart station40
python serve.py --host 0.0.0.0 --port 8780 \
  --board-url http://<看板地址>:8766 --autostart station40

# 环境检查与 engine 导出（在 Orin 上执行）
python deploy/orin/check_env.py
python deploy/orin/export_engines.py --station station40 --dry-run
python deploy/orin/export_engines.py --station station40
```

本仓库不含前端；看板页面与复核、合规统计都由 PC / 看板端实现，Orin 只提供 MJPEG 与 WebSocket/SSE 数据。

## 3. 代码地图

| 路径 | 作用 |
| --- | --- |
| `edge/core/paths.py` | `ROOT`、`DATA_DIR` |
| `edge/core/config.py` | 读取已发布工艺／绑定、动作库 |
| `edge/core/kernel.py` | **唯一判定内核**：前置、数量、返工、间隙、`next_steps` |
| `edge/core/recognition/engine.py` | 识别的唯一实现：画面事实 → 观察 |
| `edge/core/recognition/primitives.py` | 识别原语与去抖成段；参数说明 `config/recognition.json` |
| `edge/core/facts/` | 取帧提取检测框、MediaPipe 手、笔头关键点；`facts/hands.py` 不 import mediapipe |
| `edge/core/run/view.py` | 按播放时间生成节点状态、构造内核输入 |
| `edge/core/run/videos.py` | 录像登记读取与 sha256 |
| `serve.py`（仓库根目录） | 进程入口薄封装：转调 `edge/main.py` |
| `edge/main.py` | 应用装配、命令行参数、FastAPI 边缘服务（8780） |
| `edge/api.py` | Orin 接口：工位、轮记录、工单、操作员、模型下发、控制、SSE/WebSocket/MJPEG |
| `edge/settings.py` | 读取 `config/settings.json` 的进程级运行参数；缺项用默认值，未知参数报错 |
| `edge/runtime/live.py` | 实时运行时：取流 → 采样 → 识别 → 内核 → 轮记录／事件／控制指令 |
| `edge/runtime/video_source.py` | 海康 RTSP（GStreamer 硬解）与录像回放源 |
| `edge/runtime/recorder.py` | 工位录像：按墙钟切段编码、逐帧时间、段索引、配额清理（工位配置 `recording` 段） |
| `edge/runtime/events.py` | 事件总线 |
| `edge/station/stations.py` | 工位配置与运行时装配 |
| `edge/station/deploy.py` | 接收 PC 下发的工艺与绑定（版本只增不改） |
| `edge/station/workorders.py` | 工单与操作员（本地持久化，断网可用） |
| `edge/station/models.py` | 接收 `.pt`、校验 sha256、本地转 engine、进度与失败回执 |
| `edge/records/cycles.py` / `judging.py` / `explain.py` | 轮记录、内核对结果的解释与记录结构 |
| `edge/reporting/uplink.py` / `protocol.py` | 向看板上报状态、事件、画面、轮记录与关键帧 |
| `edge/storage.py` | `platform_data/` 读写 |
| `config/published/recipes/` / `published/bindings/` | 已发布工艺、工位绑定的版本（只增不改） |
| `config/stations/` | 工位配置：视频源、上线版本指针、轮切分、runtime |
| `config/settings.json` | 运行参数：启动参数（`server`）、关键帧间隔、上报心跳/重试/超时、识别算法打分 |
| `config/atoms.json` | 动作库 |
| `config/recognition.json` | 识别原语说明与时序参数 |
| `deploy/orin/` | 部署脚本、systemd、环境变量模板 |

## 4. 配置与模型的生命周期

- 工艺和工位绑定在 PC 上“草稿 → 校验 → 发布为不可变新版本”，Orin 通过 `POST /api/edge/stations/<id>/config` 接收。版本只增不改，同版本不同内容拒绝。
- 工单通过 `POST .../workorder` 绑定工艺／模型版本；只接受本机已发布版本，没给版本就沿用当前上线版本。
- 模型：PC 下发 `.pt` + sha256；指纹必须与工位绑定登记一致（先下发引用它的绑定），engine 在本机生成。失败保留旧 engine，绑定模型未转完时状态 `partial`。
- 证据等级跟着识别配置走，默认 `candidate`；`accepted` 需要验收记录，换模型或改标准顺序会自动退回。
- 运行参数（关键帧间隔、上报重试与超时、识别算法打分）在 `config/settings.json`，缺项用 `edge/settings.py` 的默认值，未知参数直接报错；下划线开头的键（`_comments`、`_comment`）是注释，校验时忽略；改完重启服务生效。业务判据仍只在 `config/published/recipes` 与 `config/recognition.json`，不要再加一套。
- 启动参数（`host`、`port`、`data`、`configs`、`autostart`、`boardUrl`）写在 `config/settings.json` 的 `server` 分组；命令行优先级最高，看板地址还可由 `BOARD_PLATFORM_URL` 提供。新增启动参数要同时改 `edge/main.py` 的 `server_options()` 与 `config/settings.json` 的 `_comments.server`。
- PC 下发类操作（配置、工单、操作员、模型、控制、启停）必须在接口层走 `edge/api.py` 的 `notice()`：写一条 INFO 日志 + 推一条同类型事件，响应里带 `message` 摘要；失败由 `edge/main.py` 的异常处理器记 warning。不要在业务模块里另发一套。
- `config/` 里的 JSON 用 `_comments`（或已有的 `note`）写说明；**已发布版本 `config/published/**/vN.json` 不加注释字段、不改内容**，说明写在 `config/published/README.md`。

## 5. 已定的业务决定（不要悄悄改）

- 早于前置的操作，若之后在同一位置有效重做 → 返工，不判异常；没重做才是顺序异常。
- 前置可能发生在未观测时段 → 待复核，不是顺序异常。
- `max_tolerated_gap_s` 留空（任何未观测间隙都需复核），填多少由总体把控人定。
- 扭矩确认不是完成条件。
- 数量按“单次观察明确完成的累计数”，多个片段／来源不相加；同一动作同一目标的重叠证据合并为一次，来源冲突转复核。
- 工艺 v6 共 14 个检查项，全部候选级；蘸漆要求笔框“外 → 内 → 外”一次完整过程，不设停留秒数；笔尾戳罐不算蘸漆。
- 接头 A/B：靠近油位指示器的是 A；只有指示器和两个接头同帧可见才能定身份。
- 指示器标记只认人工确认（`evidenceSources: ["manual"]`）。
- MediaPipe 左右标签在未镜像视频上是反的，不要用左右标签做判断。
- 轮切分：第一次识别到工步动作开始；内核判定完成时结束；或 120 秒无动作按未完成结束；不设最长时长。
- 合规率按轮统计，任何一步失败该轮即 NG；人工复核优先；待复核单列，不进分母（统计在 PC/看板侧实现）。
- 标准耗时字段 `standardS` 目前没有数据，不能编。
- 控制指令语义：暂停只停采样与判定（取流、预览继续）；复位丢弃未结束轮不写记录；强制跳过按人工观察注入，位置类必须给目标、次数类必须给数量；抓拍存最近采样帧；清空缓存只清内存关键帧环。

## 6. 未决问题（等总体把控人决定）

1. 11-23 草稿是否发布（标准顺序版 F1 31% → 79%，换序那一步会变成提示 + 未完成）。
2. `max_tolerated_gap_s` 填多少。
3. 批次 1 的时序机制（`exitDebounceFrames`、`voteFrames`、`holdOccludedFrames`）在哪些检查项打开；不要打开 F1 手形过滤（参考录像上误拒 6 只真手）。
4. 15 类检测器里的“指示器工装”和 `wrench_head_indicator` 是否同一物体。
5. 接头 A/B 身份：油箱会转动，需要按朝向或相对位置定身份。
6. 需要条件分支或返工循环时，给一个具体例子再扩展内核。
7. 新录像：没有第二条录像，就做不了独立验收；这是最大的卡点。
8. 相机接口统一：RTSP 网络相机，还是 USB3 工业相机 + MVS SDK。

## 7. 坑

- **OpenCV 跳帧不可靠**：HEVC 录像用 `POS_MSEC` / `POS_FRAMES` 会取错帧或失败。一律从头顺序解码。
- 原片 HEVC 浏览器放不了，平台转 VP8 WebM（一次约 12 分钟）；测试里出现 `VP80 is not supported` 是正常的。
- 模型按 sha256 找文件，不要按路径找；`models/pt` 下的权重与绑定登记一致才会加载。
- TensorRT engine 只能在构建它的设备与 TensorRT 版本上用；换机必须重新导出。
- 两个 React Flow 画布同页时必须各自独立 id；浏览器自动化测试画布时先截图强制绘制。
- 动作编号 13／14（倒酒精／蘸漆）和物体编号 13／14（罐／笔）是两套编号；模型标签 0 是背景。

## 8. 文档

- 本仓库：`README.md`（目录、接口、运行）、`deploy/orin/README.md`（部署与排查）、`设计.md`（总体设计要求）。
- PC 侧的工序定义、设计稿、调研、优化项清单不在本仓库。
