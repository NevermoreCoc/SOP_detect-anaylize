# CLAUDE.md：给接手 agent 的项目说明

本文件给在本仓库工作的 AI agent（及想看细节的工程师）读。给人看的简版在 [docs/交接说明.md](docs/交接说明.md)。
截至 2026-12-04；最后一次代码提交 `45d3a2b`（2026-11-23）。

## 0. 交接背景与角色

- 原负责人转为**总体把控**：业务定义、阈值、是否发布、硬件采购、对外沟通由其决定。
- 新同事负责**技术**：代码、模型、部署。
- 凡涉及业务定义（标签含义、阈值、区域位置、判据、合规口径、是否发布）的地方，**停下来问总体把控人**，不要自己编值。第 6 节列出了已定的决定，第 7 节列出了还没定的问题。

## 1. 项目一句话

视频识别装配工位上的操作，按 SOP（标准作业程序）判定每一轮是否做全、做对。首个场景是 **40 工位油箱组件装配**。分三层：

1. **识别**：YOLO 检测零件／工具、YOLO-pose 识别油漆笔笔头、MediaPipe 识别手 → 逐帧“画面信息”（facts）。
2. **规则识别**：`recognition_engine.py` 按工艺里每个检查项的识别配置，把画面信息变成“观察”（某检查项在某段时间发生、对哪个目标、证据等级）。
3. **判定**：`sop_kernel.py` 按前置关系、数量、目标位置判每一轮：完成、缺失、顺序异常、返工、待复核、无法观测。

外面包着两个前端：**工程端**（配置、运行回放、真值、训练、回归，PC 上用）和**运营端看板**（实时识别、工位屏、合规、节拍、追溯，计划在 Orin 上跑）。

## 2. 工作规则（原负责人明确要求，必须遵守）

- **先说计划再改**。动手前讲清要改什么、为什么。
- **提交信息用中文**，一个工作项提交一次。提交前跑全部测试：
  `.venv\Scripts\python.exe -m unittest discover -s tests`（2026-12-04：411 个用例全部通过，约 1 分钟）。
  前端纯函数另有：`node --test prototype_sop/test/*.test.mjs`，画布：`cd prototype_sop/canvas && npm test`。
- **每个新模块配单元测试**。不需要视觉的逻辑与 cv2／mediapipe／ultralytics 分开（这些库只在用到时导入）。
- **不编造数据**。演示、合成数据必须标明（如 `source=synthetic`）。没给的值（标准耗时、扭矩范围等）留空，不要填“合理默认值”。
- **不改、不删原始视频**（`D:\sop_vibe\videos`、`examples/input/`）和 `data/` 下的旧 CSV。
- **行尾 LF**，仓库 `core.autocrlf=false`。Windows 上 Python `write_text` 会写成 CRLF，写文件请用 `write_bytes` 或 `open(..., newline="\n")`。
- **平台优先于演示**：新的识别能力（规则、检测器、渲染）必须能通过平台的“工艺 → 工位绑定 → 识别引擎 → 内核”链路配置，不能另写一套带自己判定逻辑的脚本。发现第二套判定实现或重复的工步定义，要指出来。
- **判定只在 `sop_kernel.py`**。看板、演示、回放都只读内核结果。Python 是唯一内核，JS 判定引擎已删除。
- 改内核或换模型前，用“回归对比”（第 5.4 节）看清变化。
- **验收纪律**：参与过训练的录像只能出“开发诊断”，`evaluate_recognition.py --role acceptance` 会拒绝它们。目前**唯一的油箱录像就是训练录像**，所以现有所有指标都只是开发诊断，不是准确率。
- **借鉴代码**：原负责人已取得调研过的 GitHub 仓库授权（EricPomerantz/SOP、TheDoorIsUnlocked/VisionInspectionSystem、MacTian/AI-SOP、xiabie666/AI-SOP、TimSchoonbeek/IndustReal 等，清单见 `docs/research/借鉴复用明细_20261103.md`），可以拷代码，但**文件头要注明来源仓库、路径和 commit**。Ultralytics（AGPL）的商用授权**不在**此范围内，不要假设已覆盖。

## 3. 环境与常用命令

- Windows 10，Python 3.10.11，虚拟环境 `.venv`（不在 git 里，按 `requirements-platform.txt` 重建；它依次包含 `requirements-detector.txt`、`requirements.txt`，torch 2.6.0 CPU 版、ultralytics 8.4.176、mediapipe 0.10.14、fastapi 0.115.12）。
- Node 24（只在改画布／看板前端源码时需要；打包产物已入库，运行时不需要 Node）。
- 本机 CPU：i5-12500，无 GPU。

```powershell
# 工程端平台（配置、运行回放、真值、任务、模型、回归），http://127.0.0.1:8767/
.\.venv\Scripts\python.exe prototype_sop/server.py
# 沙盒：用配置副本试发布，不改仓库
.\.venv\Scripts\python.exe prototype_sop/server.py --port 8768 --configs platform_data/sandbox/configs --data platform_data/sandbox/data
# 看板预览（同一服务，入口 /board.html）
.\.venv\Scripts\python.exe prototype_sop/server.py --port 8769 --data platform_data/board_preview
# 边缘看板服务（Orin 上用）
python -m prototype_sop.board.serve --host 0.0.0.0 --port 8780 --autostart station40
# 前端打包（改了 prototype_sop/canvas/src 后）
cd prototype_sop/canvas; npm install; npm run build; npm run build:board
```

`.claude/launch.json` 已配好 `sop-platform`（8767）、`sop-platform-sandbox`（8768）、`sop-board-preview`（8769）三个预览。

## 4. 不在 git 里、但必须一起交接的东西

`.gitignore` 排除了视频、权重、`outputs/`（约 4 GB）、`platform_data/`（约 420 MB）。**只 `git clone` 跑不起来**，需要把整个目录（或至少以下内容）拷给接手人：

| 内容 | 位置 | 说明 |
| --- | --- | --- |
| 参考录像 | `examples/input/40工位油箱组件.mp4` | 唯一的油箱录像，sha `c588fdce…`，544×960 竖屏、HEVC、约 500 秒；一轮参考区间 150–346 秒 |
| 在用模型权重 | `outputs/detector_paint_20261014_01/fit/weights/last.pt`（15 类零件／工具）、`outputs/pen_keypoints_v2_20261016/fit/weights/last.pt`（笔头／笔尾关键点）、`outputs/wrench_heads_v1_20261017/fit/weights/last.pt`（两类扳头） | 工位绑定 v3 按 sha256 校验，指纹不符拒绝加载 |
| 画面信息缓存 | `platform_data/facts/`、`outputs/facts_full_cycle_20261016` | 免得重跑提取 |
| 运行记录 | `platform_data/runs/` | 9 次运行；`20261118-143943-65ff`（v6）是保存真值用的那次 |
| **未发布的草稿** | `platform_data/drafts/recipes/oil-tank.json`、`platform_data/drafts/bindings/oil-tank-station40-reference.json` | 2026-11-23 的“标准顺序＋看结果”方案就在这里，**还没发布**。旧草稿备份在 `platform_data/backups/oil-tank.draft.backup-20261118.json` |
| 回归结果 | `platform_data/regressions/` | `20261123-120416-6d8f` 是草稿 vs v6 的对比 |
| 未提交的文档 | `docs/research/工位硬件*`、`项目硬件采购推荐清单_20261103.md`、`工位视觉相机与镜头选型调研_20261029.md`、`docs/design/油箱装配工位硬件布局.png` | 硬件方案的现行版本，**还没进 git**，由原负责人决定是否提交 |
| 其他未跟踪 | `图像标注_紧固标识_8张.zip`、`tmp/`（`tmp/quality_application` 与本项目无关） | 不必交接 |

## 5. 代码地图

### 5.1 核心链路（根目录）

| 文件 | 作用 |
| --- | --- |
| `extract_video_facts.py` | 按工位绑定的模型清单，顺序读帧（10 帧/秒）提取检测框、MediaPipe 手、笔头关键点 → `detections.jsonl` 等 |
| `hand_facts.py` | 手部事实层：握持点、握持手、握紧程度 `finger_curl`、手形校验。**不 import mediapipe**，各工步共用 |
| `recognition_primitives.py` | 识别原语：`held`／`notHeld`／`contact`／`inRegion`／`seen`／`notSeen`／`handMotion`／`pickedUp`／`putDown`、身份、去抖成段。参数说明 `config/recognition/primitives.v1.json` |
| `recognition_engine.py` | 校验识别配置；把画面信息变成内核观察。**识别的唯一实现** |
| `sequence_alignment.py` | 标准顺序全局单调对齐（11-23 新增），对不上的完成写 `hints.jsonl` |
| `sop_kernel.py` | **唯一判定内核**：前置（`all`／`same_target`）、数量（累计、不相加）、返工、间隙、`merge_repeats`、`next_steps` |
| `evidence_adapter.py` | 外部标签事件（LSTM、人工复核表）→ 内核证据的唯一转换 |
| `sop_configs.py` | 读取已发布的工艺／绑定版本 |
| `sop_run_view.py` | 按播放时间生成节点状态快照（回放页与演示视频共用） |
| `truth_timeline.py` | 工步真值：起草、校验、对照（F1、顺序相似度、平均延迟）、版本存储 |
| `evaluate_recognition.py` | 事件级／整轮评测，带训练谱系检查（拒绝在训练录像上做 acceptance） |
| `tune_recognition.py` | 按保存的真值为各检查项挑时序参数，生成草稿 |
| `frame_dataset.py` | 真值 → 每 0.1 秒一行的标签＋特征表（为将来的 MS-TCN 逐帧模型准备） |
| `identity_stability.py` | 接头 A/B 身份稳定性分析，只出报告 |
| `video_registry.py` | 录像登记（`data/video_registry.json`），带用途：训练／调参／测试 |
| `job_progress.py`、`benchmark_models.py`、`train_box_detector.py`、`train_pen_keypoints.py` | 后台任务用的训练、测速脚本 |
| `render_demo_video.py`、`render_sop_video.py` | 演示视频，节点状态来自内核 |

根目录还有大量 10 月中上旬的数据集构建、试训、诊断脚本（`build_*`、`prepare_*`、`review_*`、`summarize_*`、`train_detector_trial.py`、`*paint*` 等）以及更早的手部 LSTM 管线（`1_data_collector.py`、`2_train_model.py`、`3_inference.py`、`legacy/`）。它们是历史试验，平台不依赖；改之前先 grep 是否还有引用。`config/step_rules_oil_tank.v*.json`、`config/step6_atom_rules.v1.json` 已被工艺识别配置取代，只作历史记录。

### 5.2 平台（`prototype_sop/`）

| 文件 | 作用 |
| --- | --- |
| `server.py` | FastAPI 服务，端口 8767，`--configs`／`--data` 切沙盒 |
| `platform_api.py`、`platform_store.py` | 接口与存储 |
| `run_pipeline.py` | 一次运行：快照 → VP8 预览 → 画面信息（按录像＋模型指纹缓存）→ 识别 → 内核。单线程队列 |
| `config_publish.py` | 草稿校验、工艺与绑定成对发布、写只读新版本文件 |
| `regression.py`、`run_compare.py` | 影子运行与回归对比 |
| `jobs.py` | 后台任务（只允许固定种类：train-detector、train-keypoints、bench-model） |
| `model_registry.py` | 模型列表、单帧试跑、替换进绑定草稿 |
| `recipes/<id>/v<n>.json` | 已发布工艺（油箱 v4、v5、v6；端盖 cover v2 只用于复用演示，无视觉模型） |
| `bindings/<id>/v<n>.json` | 已发布工位绑定（油箱 `oil-tank-station40-reference` v2、v3） |
| `layouts/oil-tank.json` | 画布节点位置（不进识别指纹） |
| `stations/station40.json` | 运营端工位配置（视频源、上线版本、轮切分、runtime） |
| `index.html`、`app.mjs`、`replay*.mjs`、`config_*.mjs`、`step_wizard*.mjs`、`truth_model.mjs`、`jobs_*`、`models_*`、`compare_*` | 工程端前端（原生 ES 模块）；`*_model.mjs` 是纯函数，测试在 `prototype_sop/test/` |
| `canvas/` | React Flow 12.3.6 + React 18 源码，esbuild 打成 `canvas.bundle.js/.css` 和 `board.bundle.js`（入库） |
| `board/` | 运营端：`stations`、`cycles`（轮记录）、`stats`、`synthetic`、`judging`、`live`（实时运行时）、`video_source`（海康 RTSP／录像回放）、`api`（SSE、MJPEG）、`serve`（边缘服务）、`explain` |
| `NOTES.md` | 平台第一版的顶层设计（动作原子 → 原子实例 → 工序卡片 → 工艺版本 → 工位绑定 → 执行记录） |

### 5.3 配置与数据

- `config/atoms/library.v1.json`：动作库（页面可追加 `custom.aN`，要提交）。
- `config/adapters/`：外部标签 → 内核的适配。
- `config/sop.json`：早期的整数标签版 SOP（`sop_analysis.py` 用），已被工艺 JSON 取代主要职能。
- `data/video_registry.json`、`data/regression_set.json`（目前一个用例：参考录像 150–346 秒）。
- `data/truth/c588fdcebca03d91/oil-tank/v1.json, v2.json`：参考录像的工步真值（吕文鑫标注，工艺 v6，150–346 秒）。**注意 v2 用的是 `sop.truth.v3` 约定**（见 6.4）。
- `data/*_v*/`：各版检测、关键点、扳头数据集；`data/step6_reference_v2`：工步 6 人工依据修订版。

### 5.4 配置的生命周期

工艺和工位绑定都是“草稿 → 校验 → 发布为不可变新版本 → git 提交”。

- 加工步只改工艺；换工位或模型只改工位绑定。
- 发布时成对校验。只发布工艺时，必须对该工艺的每个已发布绑定都校验通过。
- 证据等级跟着识别配置走：默认是 `candidate`。要标 `accepted`，必须附一份验收记录，其指纹要与当前配置和模型 sha 一致；换了模型或改了标准顺序，就会自动退回未验收。演示用运行上的 `developmentTrust` 临时信任。
- 发布前在固定回归集上做影子运行，对比草稿和已发布版本：“更多 → 回归对比”。

## 6. 已定的业务决定（不要悄悄改）

### 6.1 判定语义（2026-10-16）
- 早于前置的操作，若之后在同一位置有效重做 → 记**返工**，不判异常；没重做才是顺序异常。
- 前置可能发生在未观测时段 → 证据不足（待复核），不是顺序异常。
- `max_tolerated_gap_s` 暂时**留空**（任何未观测间隙都需复核）。填多少由总体把控人定。
- 扭矩确认**不是**完成条件。
- 数量按“单次观察明确完成的累计数”，多个片段／来源**不相加**。
- 同一动作同一目标的重叠证据合并为一次；来源冲突转复核。

### 6.2 工步与判据
- 工序定义见 `SOP油箱组件装配.md`；已发布工艺 v6 有 14 个检查项：安装接头组件、安装螺母、安装指示器、紧固接头、紧固指示器、倾倒酒精（wet-pad）、擦 O 型圈、气枪清洁、安装 O 型圈、擦拭清洁（step-1）、环绕检查（step-2）、蘸漆、接头标记、指示器标记。全部是**候选**等级。
- **蘸漆**：笔框进入罐框上半部（罐口），要看到一次完整的“外 → 内 → 外”过程，不设停留秒数（与操作速度无关）。笔尾戳罐不算蘸漆。
- **接头 A/B**：靠近油位指示器的是 A。只有指示器和两个接头同帧可见时才能定身份。实测只有 10.7% 的帧能定，且会翻转（见 7）。
- **指示器标记**：只认人工确认（`evidenceSources: ["manual"]`），因为笔头被操作员头部挡住。
- **扳手**：一把扭力扳手配两个可换扳头（接头用／指示器用），用单独的两类扳头检测器识别。扳头碰到油箱也算接触。
- **手部事实**用于所有工步，不只工步 6。MediaPipe 的左右标签在未镜像视频上是反的，**不要用左右标签做判断**。
- **2026-11-23 草稿里的判据**（用户选定，尚未发布）：
  - `standardSequence` 的初值取真值 v2 的完成顺序，共 18 步；
  - install-seal：O 型圈 `notSeen` ≥ 4 秒，完成时刻取开始；
  - install-nuts：新逻辑对象 `couplingWithNut`（只映射 `coupling_with_plug_and_nut`）`seen` ≥ 4 秒；
  - install-couplings、install-indicator：零件与油箱接触且不在手里（`contact` 加 `notHeld`），连续 5 帧，完成时刻取开始。用户坚持这两步看“已装在油箱上”这个结果；
  - 环绕检查、擦拭、倾倒酒精的判据不变，只靠标准顺序压住多报。

### 6.3 运营端（2026-11-19）
- 视频源是海康 RTSP，部署在 NVIDIA AGX Orin。Orin 上**只跑实时识别和看板**；编排、训练、回归、真值留在 PC，发布的配置同步到 Orin。
- 轮切分：从第一次识别到的工步动作开始；内核判定完成时结束；或者 120 秒没有任何工步动作，就按未完成结束（NG／复核）。不设最长时长。另外预留外部触发接口（扫码、按钮、PLC）。每个工位可单独配置。
- 合规率：按轮统计，任何一步失败该轮即 NG。人工复核结果优先。待复核的轮单列，不进分母。各步失败率做成排行。
- 标准耗时是检查项的选填字段 `standardS`，**目前没有数据，不能编**。
- 合成演示轮必须标 `source=synthetic`，统计默认排除。
- JetPack 版本未知，脚本按 JetPack 6 写，并做版本检查。

### 6.4 真值约定（`sop.truth.v3`，2026-11-18）
- 只标用户关心的工步，每段从开始到完成，段之间允许空档，不允许重叠；不标 idle／off_sop。
- 没标的时间表示“没有完成任何工步”，识别在那里报的完成算误报。
- 对照规则：识别的完成时刻落在真值段内，或晚于段末不超过 1 秒，算命中。
- 建议（**尚未确认**）：标注说明里写明边界规则，从手伸向本步零件／工具开始，到完成为止。

### 6.5 硬件（2026-11-03）
- 只识别动作，不看笔尖等细节。笔尖类检查改为“油漆笔进入目标区域并停留”这类规则。
- 相机期望 1 路，最多 2 路，偏好海康。工位框架 2000×1100×2300 mm，台面高 860 mm，相机到台面约 1.3 m。
- 现行方案：海康 MV-CH120-10UC（1200 万像素、全局快门、USB3）加 8 mm 镜头，装在顶部横梁。第 2 路只在试拍发现遮挡时才加。详见 `docs/research/工位硬件选型清单_2000x1100台面_海康_20261103.md`（未提交）。
- 注意：运营端代码按 **RTSP**（海康网络相机）写；而选型清单的主推是 **USB3 工业相机**（需 MVS SDK 取流，代码里还没有）。两者要对齐，见第 7 节。

## 7. 未决问题（等总体把控人决定，不要自己定）

1. **发布 11-23 草稿吗？** 草稿 vs v6（回归 `20261123-120416-6d8f`）：F1 31% → 79%，误报 59 → 2，顺序相似度 26% → 78%，召回 78% → 72%。代价是操作员真换了顺序时，换序的那步会变成“提示 + 未完成”。
2. `max_tolerated_gap_s` 填多少？不填的话，实时看板几乎每轮都是“待复核”，合规率分母很小。另一条路是验收模型、提升证据等级。
3. 批次 1 的时序机制（`exitDebounceFrames`、`voteFrames`、`holdOccludedFrames`）要不要在哪些检查项上打开？要拿真值和回归对比来定。**不要打开 F1 手形过滤**：它在参考录像上误拒了 6 只真手。
4. v5 删掉了卡片 0 “检查油箱两圈”，新增了 step-1 擦拭清洁、step-2 环绕检查。这是有意为之吗？一直没有得到答复。
5. 15 类检测器里的“指示器工装”和 `wrench_head_indicator` 是同一个物体吗？两者的框重合。
6. 接头 A/B 身份（优化组②）：油箱在装配中会转动，按锚框分槽位的做法用不了，需要按朝向分组，或用目标之间的相对位置。
7. 真值里 253–280、288–302、309–320 秒这几段长空档，操作员在做什么？
8. SOP 是否需要条件分支或返工循环？需要一个具体例子才能扩展内核。
9. 新录像：拍摄受限。没有第二条录像，就做不了任何独立验收、T1 逐帧模型或标准轮模板。这是**最大的卡点**。
10. 相机接口要统一：选 RTSP 网络相机，还是 USB3 工业相机加 MVS SDK。
11. 优化项批次 2（R5、R6、R7、K1、K2）需要业务定义；组④（是否用 Label Studio、GPU）和组⑦（标准耗时）待定。

## 8. 当前状态与建议的下一步（技术侧）

| 部分 | 状态 |
| --- | --- |
| 判定内核、识别引擎、配置发布、回放、真值、回归、后台任务、模型页 | 已完成，有测试 |
| 运营端看板（数据层、实时运行时、5 个屏）、Orin 部署包 | 代码与测试完成，**未在真 Orin、真海康相机上跑过** |
| 标准顺序 + 看结果判据 | 机制已合并并有测试；配置只在草稿里，未发布 |
| 笔头关键点 v2 | 工艺 v4 起蘸漆用笔头点；没有新录像验收 |
| 实时性能（PC CPU） | 每秒 7.5～10 次采样，每次判定 0.1～0.25 秒 |

在没有新录像、也没有新决定的情况下，技术侧可以先做这些：

1. 把 README 中缺的“运营看板 / Orin 部署”一节补上，目前只在 `docs/design/运营看板与平台集成_设计_20261118.md` 第 9 节和 `deploy/orin/README.md` 里有。
2. 实时运行时（`board/live.py`）接入标准顺序：离线用的是全局对齐，实时需要带回退的在线版本。
3. 关键帧自动清理；复核结果回流工程端的“待处理”列表；声光／PLC 告警。这些都在设计文档第 9 节的“未做”里。
4. 到了 Orin 和相机后，按 `deploy/orin/README.md` 逐步部署。每一步有问题就停下来记录。mediapipe 在 aarch64 上有没有可用的轮子，需要在设备上确认。
5. 有了新录像后：登记为“测试”，然后跑 `evaluate_recognition.py --role acceptance`、`tune_recognition.py`，再用 `frame_dataset.py` 生成数据，训练 T1。

完整的优化项清单（编号 K／R／F／T／E／B／P，分批次 0–4）见 `docs/research/优化项总表_20261109.md`。批次 0、1 已完成。

## 9. 坑

- **OpenCV 跳帧不可靠**：这批 HEVC 录像用 `POS_MSEC`／`POS_FRAMES` 跳转，会取到错误的帧，或者直接失败。一律从头顺序解码，约 4500 帧/秒。
- 原片是 HEVC，浏览器放不了，平台会转成 VP8 WebM 预览（一次约 12 分钟）。测试里出现 `VP80 is not supported` 这类 OpenCV 警告是正常的。
- 检测器数据集里记录的原始路径 `input\...` 已经不存在了，视频现在在 `examples/input/`。按 sha 找文件，不要按路径找。
- 两个 React Flow 画布在同一页面时，必须各自用独立的 id（`sop-flow-N`），否则连线会丢。
- 浏览器自动化测试画布时，如果窗口没有绘制，React Flow 量不出节点尺寸。先截一张图，强制它绘制。
- 已保存的布局 `layouts/oil-tank.json` 优先于自动排布，直到点“自动排布”为止。
- `tests/test_recognition_engine.py` 的等价测试只在本机有 `outputs/facts_full_cycle_20261016` 时才运行，没有就跳过。
- 旧的 `reviewed_events.csv`、`action_frame_labels.csv` 把笔尾戳罐（313.0–318.4 秒）当成了蘸漆，基于它们训练的 LSTM 也带着这个错误。现在以 `data/step6_reference_v2` 为准。
- 动作编号 13／14（倒酒精／蘸漆）和物体编号 13／14（罐／笔）是两套编号，不要混用。业务工步 0 不对应模型标签 0，模型标签 0 是背景。

## 10. 文档索引

- 总变更记录：`README.md`（按日期分节，很长；最新的在“标准顺序对齐”一节）
- 工序定义：`SOP油箱组件装配.md`
- 设计稿：`docs/design/`（识别配置并入工艺、运行服务与回放页、流程画布、运营看板）
- 调研：`docs/research/`。重点看 `优化项总表_20261109.md`、`国内SOP行为识别做法调研_20261120.md`、`借鉴复用明细_20261103.md`、`中军视觉AISOP看板对照_20261120.md`，以及硬件相关的几份。
- Orin 部署：`deploy/orin/README.md`
