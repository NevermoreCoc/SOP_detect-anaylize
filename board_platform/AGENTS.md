# SOP 运营看板（board_platform）

看板只负责“接收、展示、统计”：显示 Orin 上报的实时画面、工位状态、步骤进度、轮记录和统计，不判定、不下发。工位可以先在看板登记，工位屏显示哪些工步也在看板分配，两者都只存本机。

三端分工：

- **Orin（`../orin_edge/`）**：采集、识别、判定、上报，断网也能独立运行。
- **PC（`../pc_platform/`）**：工艺编排、训练、发布配置，把配置、工单、模型下发到 Orin。
- **看板（本目录）**：接收 Orin 上报并展示；工位配置由 PC 下发后在这里展示，判定结果只读 Orin 的。

首次接手、接 Orin 前先看 [接入说明.md](接入说明.md)。

## 启动与常用命令

Python 可直接用 `../pc_platform/.venv`，也可按 `backend/requirements-board.txt` 自建（运行只需 fastapi、uvicorn，测试另需 httpx）。改前端源码时才需要 Node。

```powershell
cd board_platform
# 启动看板，默认监听 0.0.0.0:8766，本机打开 http://127.0.0.1:8766/
..\pc_platform\.venv\Scripts\python.exe serve.py
# 只在本机看、不接收 Orin 上报
..\pc_platform\.venv\Scripts\python.exe serve.py --host 127.0.0.1

# 后端测试
cd backend
..\..\pc_platform\.venv\Scripts\python.exe -m unittest discover -s tests

# 改前端源码后重新打包（输出 frontend/board.bundle.js）
cd ..\frontend\canvas
npm install
npm run build
```

入口是 `serve.py`，内部用 `uvicorn.run` 启动，并设置 `timeout_graceful_shutdown=3`（SSE/MJPEG 长连接时 Ctrl+C 最多等 3 秒退出）。

启动参数与环境变量：

| 项 | 说明 |
| --- | --- |
| `--host` / `--port` | 默认 `0.0.0.0:8766`，局域网可访问；只在本机看用 `127.0.0.1` |
| `--configs` | 已发布配置根目录，默认 `config/` |
| `--data` | 看板数据目录，默认 `platform_data/` |
| `--pc-url` | PC 工程端地址，用于“工程端”跳转和回放链接；默认按访问主机推导 `:8767` |
| `SOP_EDGE_TOKEN` | 与 Orin 共享的 Bearer 令牌，用于校验上报请求 |
| `SOP_PC_URL` | 同 `--pc-url` |

页面（`frontend/board.html`，hash 路由）：

- 总览：`#/overview`
- 工位屏：`#/station/station40`（`?kiosk=1` 为全屏模式）
- 工位配置：`#/setup`（添加工位）、`#/setup/station40`（改名称、分配工步、画面位置）
- 合规报表：`#/quality`
- 节拍分析：`#/takt`
- 追溯：`#/cycles`（`?station=` 指定工位）

## 目录与代码地图

| 路径 | 作用 |
| --- | --- |
| `serve.py` | 进程入口：装配 FastAPI、挂载页面、启动 uvicorn |
| `backend/board/api.py` | `/api/board/...`：工位、轮记录、统计、总览、步骤、关键帧、SSE、MJPEG |
| `backend/board/reporting/api.py` | `/api/edge/...`：Orin 上报接口（状态、事件、画面、轮记录、关键帧） |
| `backend/board/reporting/receiver.py` | 接收并保存 Orin 上报，维护在线状态、画面缓存和当前一轮的实时关键帧（只在内存） |
| `backend/board/reporting/local_video.py` | Orin 异常或未启动时，按 PC 下发的工位视频源（相机/录像）在本地取流兜底 |
| `backend/board/station/videos.py` | 看板本机录像库：保存 PC 下发时上传的离线录像，供独立播放 |
| `backend/board/station/playback.py` | 看板录像回放进度与快进：看板是回放时间基准，Orin 识别启动和快进时跟随 |
| `backend/board/reporting/events.py` | 事件分发，供 SSE 和 MJPEG 长连接使用 |
| `backend/board/station/stations.py` | 读取和校验工位配置；`recipe_steps()` 提供工艺步骤列表 |
| `backend/board/station/display.py` | 看板本机显示偏好：每工位实时画面旋转角度（`platform_data/stations/<工位>/display.json`） |
| `backend/board/station/layout.py` | 工位屏的工步分配：分组、顺序、不在本屏显示的工步、画面位置（`platform_data/stations/<工位>/layout.json`） |
| `backend/board/station/setup.py` | 在看板登记、修改、删除工位；PC 下发后转为以 PC 为准 |
| `backend/board/station/deploy.py` | 接收 PC 下发的工位配置和已发布版本（版本只增不改） |
| `backend/board/records/cycles.py` | 轮记录 `sop.cycle.v1` 的保存、去重、读取 |
| `backend/board/records/stats.py` | 合规率、步骤排行、耗时分布、趋势统计 |
| `backend/board/storage.py` | `platform_data/` 路径与 JSONL 读写 |
| `backend/board/core/config.py` | 只读读取已发布工艺和工位绑定 |
| `config/` | 已发布配置的只读副本与工位配置（见下） |
| `frontend/canvas/src/board/live_model.js` | 实时页的纯逻辑：数据是否过期、当前阶段、提醒去重、不合格步骤、只认当前一轮的关键帧（测试在 `canvas/test/`） |
| `frontend/canvas/src/board/` | React 前端源码；`npm run build` 生成 `frontend/board.bundle.js` |
| `frontend/canvas/src/board/layout_model.js` | 工步分配的纯逻辑：分组显示、本屏的下一步、编辑操作（测试在 `canvas/test/`） |
| `frontend/canvas/src/board/step_board.js`、`step_board.jsx` | 工位屏的版面计算（画面与手风琴的位置、`accordionPlan()` 各大类的收放和高度、默认 1224/1044 比例）、结果/断线横幅、提醒、进度、详情弹窗 |
| `frontend/canvas/src/board/accordion.jsx`、`photo.jsx` | 工位屏手风琴：大类收起/展开、关键帧格子、图片加载失败重试 |
| `frontend/canvas/src/board/overview_model.js`、`report_model.js`、`setup_model.js` | 总览、报表、工位配置页的纯逻辑（测试都在 `canvas/test/`） |
| `frontend/board.css` | 主题变量（深浅两套）和公共样式；各页样式在 `overview.css`、`station.css`、`reports.css`、`setup.css` |
| `frontend/board.html`、`board.bundle.js` | 页面和打包产物（入库，运行时不需要 Node） |

## 接口

看板页面使用：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/board/config` | 返回 PC 工程端地址（仅跳转用） |
| GET | `/api/board/stations`、`/api/board/stations/<工位>` | 工位列表和详情（含校验错误、实时状态、工艺步骤 `steps`、显示偏好 `display.rotation`） |
| POST | `/api/board/stations/<工位>/config` | PC 下发工位、工艺和绑定，看板落盘后即可显示该工位 |
| GET | `/api/board/setup-options` | 登记工位时可选的已发布工艺、工位绑定和本机录像 |
| POST | `/api/board/stations` | 登记新工位（只写本机，`origin: "board"`） |
| POST / DELETE | `/api/board/stations/<工位>/setup`、`/api/board/stations/<工位>` | 改名称和产线；视频源、版本、删除只对还没由 PC 下发的工位开放，有轮记录的不能删 |
| POST | `/api/board/stations/<工位>/layout` | 保存工步分配，`{reset: true}` 恢复按工序卡片分组 |
| POST | `/api/board/stations/<工位>/display` | 保存看板本机显示偏好：画面旋转角度 `rotation`（0/90/180/270），不下发 Orin |
| HEAD/POST | `/api/board/videos/<sha>` | 查询/上传 PC 下发的离线录像文件（看板本机独立播放） |
| GET/POST | `/api/board/stations/<工位>/playback` | 查询录像回放进度 / 快进或跳转（`fastForward` / `seek` / `restart`） |
| GET | `/api/board/stations/<工位>/cycles`、`/cycles/<轮>` | 轮记录列表和详情 |
| GET | `/api/board/stations/<工位>/summary`、`/api/board/overview` | 单工位统计和总览 |
| GET | `/api/board/stations/<工位>/cycles/<轮>/keyframes/<名>` | 关键帧图片 |
| GET | `/api/board/stations/<工位>/live`、`/events`、`/preview.jpg`、`/preview.mjpg` | 实时状态（含 `video.mode=edge/edge-standby/local/none`、`videoKind` 与本地源状态）、SSE 事件流和画面；可带 `?mode=live|replay` 按当前查看的数据源过滤视频 |
| GET | `/api/board/stations/<工位>/live/keyframes/<cycle>/<名>` | 当前一轮刚完成步骤的关键帧（带 `?v=`，缓存 1 小时）；不是当前一轮或没有这张返回 404。清单在 `/live` 的 `liveKeyframes: {cycle, frames: {<check 或 check@target>: {t, v}}}`，没有时为 `null` |

Orin 上报使用（带 `Authorization: Bearer $SOP_EDGE_TOKEN`）：

- `POST /api/edge/stations/<工位>/status`：状态心跳
- `POST /api/edge/stations/<工位>/events`：结构化事件
- `POST /api/edge/stations/<工位>/preview.jpg`：预览图
- `POST /api/edge/stations/<工位>/cycles/<轮>`：轮记录（只接受 `source=live|replay`）
- `POST /api/edge/stations/<工位>/cycles/<轮>/keyframes/<名>`：关键帧（需已在轮记录里登记）
- `POST /api/edge/stations/<工位>/live/<cycle>/keyframes/<名>?t=<流内秒数>`：一轮进行中的关键帧，不用先登记。只存内存、每工位只留当前一轮，最多 200 个步骤；文件名为 `check.jpg` 或 `check__target.jpg`，`cycle` 是 Orin 的 `cycleKey`。收到后发 SSE 事件 `{type:"keyframe", station, cycle, key, t, v}`，`v` 只增不减

## 配置与数据

- `config/recipes/<id>/v<n>.json`、`config/bindings/<id>/v<n>.json`：已发布版本，只读。
- `config/stations/<id>.json`：工位配置，由 PC 下发更新。
- `config/atoms/library.v1.json`：动作库；`config/recognition/primitives.v1.json`：识别原语参数。
- `platform_data/stations/<工位>/cycles.jsonl`：轮记录，按 `id` 去重接收；内容冲突会报错。
- `platform_data/stations/<工位>/keyframes/<轮>/`：关键帧图片。
- `platform_data/stations/<工位>/layout.json`：工位屏的工步分配。
- `platform_data/stations/<工位>/display.json`：看板本机显示偏好（实时画面旋转角度）。

页面展示约定：

- 工位屏步骤区优先显示 SSE 快照；没有快照时退回轮询状态里的 `cycle.snapshot`；两者都没有时按工艺步骤显示为“待执行”，不会空白。
- 工位屏实时画面支持看板端旋转（0/90/180/270，按钮在状态栏），角度按工位保存在 `display.json`。看板在 Orin 状态心跳响应里带回该角度，Orin 先旋转预览画面再画检测框，标签保持正向；Orin 尚未同步时页面临时补转，不会出现画面歪斜。只影响看板展示，不改 Orin 取流与识别判定。
- 看板视频显示与 Orin 检测判定解耦，支持 PC 下发配置的两种视频源：
  - 相机实时流：Orin 运行识别时看板显示带检测框的 `preview.jpg`；Orin 识别未启动、停止或出错时，Orin 独立视频推流会继续上报原始 `video.jpg`，看板自动切到 `video.mode=edge-standby`，检测判定暂停但视频不断。Orin 服务完全不可达时，看板尝试按 `source` 直连 RTSP/USB（需相机凭据），MVS 直连 Orin 无法由看板直接取流。
  - 离线录像：PC 下发时通过 `POST /api/board/videos/<sha>` 把录像上传到看板 `platform_data/videos/`，看板本机独立播放（`video.mode=local`），不依赖 PC 或 Orin 在线；PC 再次下发时同步更新看板工位的 `source`。RTSP 账号用环境变量 `<credentials>_USER/_PASSWORD` 或 `platform_data/stations/<工位>/secrets.json`。
- 录像回放以看板进度为准：工位屏支持“快进 30 秒”，`/playback` 的 `positionS/version` 持续推进；Orin 识别启动时读取当前进度并从该位置开始识别，识别过程中也会跟随快进跳转。总览卡片显示“实时视频/回放录像”和“识别中/未识别”（只有 Orin 识别运行中才显示识别中）。
- 顶部“实时/录像回放”数据源筛选为二选一（始终只选中一个，默认实时），同时决定工位视频查看类型：选实时时，工位屏和总览只按实时视频处理，Orin 若仍在放录像或实时流未启动都不会回退显示回放录像（无画面就黑屏/提示没有实时画面）；选录像回放时才显示本地录像或 Orin 的录像识别画面。
- 状态显示为“接入状态 + 识别状态”：实时模式下，Orin 视频流服务（`video_serve.py`）未启动为“未接入 未识别”，启动后为“已接入 未识别”（看板可看实时视频），Orin 识别服务运行后为“已接入 识别中”（实时视频带检测框）；实时画面只来自 Orin 实时流/识别预览，不再由看板直连相机兜底。回放模式接入状态看本机录像或 Orin 回放预览。
- 数据可信度：心跳超过 15 秒没到（`lost`）或看板服务连不上（`offline`）时，工位屏步骤置灰、撤下操作指令（停在的那一步标“中断前做到这里”）并写明“数据停在几点”；总览卡片标“Orin 断连”。`paused=true` 显示“已暂停”，不算识别中。
- 相机断线（心跳 `source.state=reconnecting`）、识别出错、停止或加载中时，工位屏主横幅写明“现在的操作不会被识别”，不显示上一轮的“合格”；上一轮结果降到“上一轮”按钮。
- SSE 断开时由 3 秒轮询补上提醒、提示音和本轮结束；内核撤销的问题（返工做好）从本轮提醒里去掉。
- 识别正常时，一轮结束后结果保留到下一轮开始，不合格／待复核列出具体步骤；下一轮开始后移到“上一轮”。
- 实时提醒：Orin 事件为 `{type: "issue", issue: <问题类型>, label, target_id, message}`；旧版把问题类型直接放在 `type`，页面两种都认。轮进行中的 `missing_step`／`incomplete_requirement` 只表示还没做到，不提醒。
- 提示音默认关，按工位记在本机浏览器，全屏页也能开关；浏览器要求页面被点过一次才能出声，未满足时页面会提示。
- 工位屏“识别设备”显示 Orin 上报的 `accelerator`：`CPU`、`GPU` 或 `NPU`（Jetson AGX Orin）。
- 工位版本优先显示 Orin 心跳里的 `deploy`（实际运行版本）；Orin 离线时退回工位文件里的版本。
- 合规率按轮统计，待复核轮单独列出，不进分母；看板不重新判定。

## 工作约定

- 看板只做展示：判定只在 `orin_edge/edge/judging/kernel.py`，看板只读 `kernelStatus` / `result`，不重算、不改判。
- 不编造业务值（标准耗时、阈值、合规口径），需要时先问负责人。
- 不生成演示或合成数据，也不接收 `source=synthetic`。
- 看板不向 Orin 下发，不提供启停或换轮接口，也不改 PC 已下发工位的视频源和上线版本；这些归 PC 或 Orin。看板登记的工位只是占位：Orin 用同一标识上报后才有数据，PC 对它下发后以 PC 为准。
- 工步分配只影响显示：Orin 照常判定全部工步。没分配到本屏的工步出错时必须仍然提醒；工艺换版后新增的工步进“其他工步”，不能丢。
- 工位屏是手风琴：大类＝“配置本屏”里的分组，小类＝工步。当前大类展开，每步一行；做完的收起，但关键帧仍看得到；没开始的只写名称。点大类可展开或收起，换步后自动收回；点步骤看大图和判断依据。放不下时按 `step_board.js` 的 `LEVELS` 逐级缩小图片，最后才滚动。`ACC` 里的尺寸和 `station.css` 的 `.ac-*` 一一对应，改一处要改两处。画面有 main（大）／side（小）／off（不显示、不拉流）三种；竖屏上下排，窄于 760px 单列滚动。没分配到本屏却出错的工步标“不在本屏”。
- 关键帧必须是这一轮、这一步自己的：只显示 `cycle` 与当前 `cycleKey` 相同的图；没有就写“无关键帧”，不能拿实时画面或别的步骤的图顶替。旧版 Orin 没有 `cycleKey`，一轮结束后才显示。
- 浏览器对同一主机约 6 个连接，所有标签页共用：后台标签页会断开事件流和画面（开了提示音的保留事件流）；总览超过 2 个工位时改用轮询。
- 页面不能假定工步数量：步骤来自 Orin 快照或工艺，按 `layout_model.js` 的 `arrange()` 分组显示。
- 行尾 LF、UTF-8 无 BOM；改前端源码后要重新执行 `npm run build`。
- 上报接口注意与 Orin 保持协议一致；轮记录的关键帧必须先登记再上传；实时关键帧（`/live/...`）不登记也不写盘，正式证据以轮记录为准。

## 测试

前端纯逻辑：`cd frontend/canvas; npm test`（Node 自带测试，不需要先安装依赖）。

`backend/tests/` 全部使用 `unittest`，不依赖真实 Orin：

- `test_board_data.py`：工位、轮记录、统计、页面接口、工艺步骤列表
- `test_board_edge.py`：上报接收、令牌、去重、关键帧（含实时关键帧）、识别设备字段

```powershell
cd backend
..\..\pc_platform\.venv\Scripts\python.exe -m unittest discover -s tests
```
