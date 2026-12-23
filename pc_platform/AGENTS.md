# PC 工艺管理平台（pc_platform）

PC 端负责两件事：

1. **工程侧**：工艺编排、工位绑定、模型训练与登记、发布不可变版本，并把配置、工单、操作员和模型下发到 Orin，同时同步到看板。
2. **本地验证**：在 PC 本地执行识别/判定、录像离线运行、回放、真值评测、回归对比、规则试算、模型试跑与测速。

PC 与 Orin 使用同一套算法，是两处部署，不是重复实现。

三端分工：

- **Orin（`../orin_edge/`）**：产线端采集、识别、判定、上报，断网也能独立运行。
- **PC（本目录）**：编排、训练、发布、下发、本地离线验证与报表。
- **看板（`../board_platform/`）**：展示 Orin 上报的轮记录、状态、关键帧和统计。

## 启动与常用命令

环境为 Windows 10 + Python 3.10，虚拟环境 `backend/.venv`。本地离线运行/回放需要 MediaPipe、PyTorch/Ultralytics、OpenCV；训练也需要 PyTorch/Ultralytics。

> 注意：MediaPipe 的 C++ 资源加载在 Windows 上不支持含中文的路径。项目路径含中文时手部提取会报找不到 `hand_landmark_tracking_cpu.binarypb`，建议放到纯英文路径或单独做路径兼容处理。

入口是 `serve.py`，内部用 `uvicorn.run` 启动，并设置 `timeout_graceful_shutdown=3`（有长连接时 Ctrl+C 最多等 3 秒退出）。

```powershell
cd pc_platform
.\backend\.venv\Scripts\python.exe -m pip install -r backend/requirements-platform.txt

# 启动 PC 管理服务，默认 http://127.0.0.1:8767/
.\backend\.venv\Scripts\python.exe serve.py
.\backend\.venv\Scripts\python.exe serve.py --host 0.0.0.0 --edge station40=http://<Orin地址>:8780 --board http://<看板地址>:8766

# 后端测试（在 backend/ 下）
.\.venv\Scripts\python.exe -m unittest discover -s tests

# 前端测试与打包（在 pc_platform/ 下）
node --test frontend/test/*.test.mjs
cd frontend/canvas
npm test
npm run build
```

启动参数：

| 参数 | 说明 |
| --- | --- |
| `--host` / `--port` | 默认 `127.0.0.1:8767` |
| `--configs` | 已发布配置根目录，默认 `backend/app/` |
| `--data` | 平台数据目录，默认 `platform_data/` |
| `--edge` | 默认 Orin 地址，如 `station40=http://192.168.1.20:8780`；页面里保存的地址优先 |
| `--board` | 看板地址，下发工位时同时发一份；也可用环境变量 `BOARD_PLATFORM_URL` 或页面保存 |

修改配置校验、模型管理或下发相关代码后，必须重启旧服务进程才能验证新代码。

## 目录与代码地图

```text
pc_platform/
├── serve.py                     # 进程入口
├── backend/
│   ├── app/                     # 唯一后端包
│   │   ├── api.py               # FastAPI 路由
│   │   ├── publish.py           # 草稿、成对发布、不可变版本
│   │   ├── configs.py           # 配置读写与校验、动作库、原语元数据
│   │   ├── kernel.py            # 判定内核（与 Orin 同源）
│   │   ├── requirements.py      # 要求校验
│   │   ├── storage.py           # 平台数据 Store
│   │   ├── protocol.py          # PC → Orin HTTP
│   │   ├── runs/                # 运行、回放、判定、回归、对比、任务队列
│   │   ├── models/              # 模型清单、训练信息、试跑与登记
│   │   ├── recognition/         # 手部事实、识别原语、识别引擎
│   │   ├── analysis/            # 事实提取、流程分析、运行视图
│   │   ├── video/               # 录像登记、轮切分、真值时间线、区域、从 Orin 拉录像
│   │   ├── dataset/             # 数据集构建与标注
│   │   ├── training/            # 训练、调参、测速
│   │   ├── render/              # 评审视频渲染
│   │   ├── station/             # 工位、连接、换型、工单、模型下发、实时控制、录像设置
│   │   └── reporting/           # 下发留痕、异常与报表
│   ├── app/recipes|bindings/    # 已发布不可变配置
│   ├── config/                  # 动作库、识别原语和旧版规则配置
│   ├── docs/                    # 交接说明、SOP、设计稿、调研、历史研发记录
│   ├── data|examples|outputs|platform_data/  # 数据、样例、产物与平台数据
│   ├── 1_data_collector.py、2_train_model.py、3_inference.py、video_review.py  # 旧入口脚本
│   └── tests/
└── frontend/
    ├── index.html、app.mjs
    ├── pages/                   # 编排、工位、训练任务、模型管理、回放、录像、对比等页面
    ├── models/                  # 前端页面逻辑
    ├── canvas/                  # React Flow 画布源码与 dist 产物
    └── test/
```

## 当前功能

### 本地识别、回放与验证

- 算法源码：`backend/app/` 下的 `kernel.py`、`recognition/`、`analysis/`、`video/`、`runs/`、`models/`、`training/`。
- 后端接口：`/api/runs*`（`DELETE /api/runs/{id}` 删除一条已结束的运行记录）、`/api/runs/{id}/truth`、`/api/regressions*`、`/api/regression/set`、`/api/compare`、`/api/evaluate`、`/api/simulate`、`/api/reference`、`/api/models/trial`、`/api/jobs*`（含 `bench-model` 测速）、`/api/videos/{sha}/file`（供看板离线时下载已登记录像）。
- 运行记录删除：运行与回放页每条已结束记录可点“删除”，删除 `platform_data/runs/<id>/`（回放数据、确认记录、关键帧）；录像、真值、facts/preview 缓存和回归记录保留。排队中或运行中的记录不能删除；被回归对比引用但已删除的运行会显示为“已删除”，不影响回归列表。
- 前端页面：工艺编排、工位管理、运行回放、真值评测、回归对比、规则试算、模型单帧试跑与测速、录像管理。
- 模型本地试跑与测速：训练脚本的 `predict` 命令和 `bench-model` 任务。

### 发布与下发

1. 工艺与绑定编辑后自动保存到 `platform_data/drafts/`。
2. 发布时做完整校验：schema、标识、卡片/检查项、动作/角色/对象/模型引用、前置关系、数值结构、识别参数合法性。
3. 发布版本写入 `backend/app/recipes|bindings/<id>/v<n>.json`，已有版本绝不覆盖。
4. 通过 `POST /api/stations/<id>/push` 下发到 Orin。Orin 接收时会再校验一次，失败则拒绝上线。
5. 同一页可以下发工单、操作员和 `.pt` 权重；Orin 本机转 engine。下发工位成功后同步给看板，看板失败只记录异常，不回滚 Orin。

页面操作：打开 `http://127.0.0.1:8767/#stations` 的“工位、工单与模型下发”，先填每个工位的 Orin 地址并保存（写入 `platform_data/edges.json`，立即生效，不用重启），再填操作人并点击“下发换型”。也可以直接调接口：

```powershell
Invoke-RestMethod -Method Put -ContentType 'application/json' -Body '{"url":"http://192.168.1.20:8780"}' http://127.0.0.1:8767/api/stations/station40/edge
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body '{"by":"工艺B","note":"换型"}' http://127.0.0.1:8767/api/stations/station40/push
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body '{"number":"WO-0001","product":"油箱A","batch":"B1","by":"工艺B"}' http://127.0.0.1:8767/api/stations/station40/workorder
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body '{"weights":"outputs/detector_paint_20261014_01/fit/weights/last.pt","by":"算法C"}' http://127.0.0.1:8767/api/stations/station40/models
```

下发只传已发布版本内容和工位模板，不传相机账号。Orin 没有该工位时会按模板自动创建；已有工位只更新上线版本，不覆盖现场视频源和运行参数。同步给看板的副本会更新看板工位的 `source`；录像源还会把录像文件流式上传到看板 `/api/board/videos/<sha>`（看板已有同指纹则跳过），供看板在 Orin 异常时独立播放。权重以 `.pt` + sha256 + base64 下发，engine 由 Orin 按本机 TensorRT 版本导出，指纹必须与工位绑定登记的模型一致。没有配置 Orin 地址时不能下发。

相关接口还有：`GET/PUT/DELETE /api/settings/board`（看板地址）、`POST /api/stations/<id>/edge/test`（测试连接）、`GET /api/model-dispatch/candidates`、`GET /api/stations/<id>/model-conversion`、`GET /api/workorders`、`POST /api/stations/<id>/operator`、`GET /api/stations/<id>/live`、`POST /api/stations/<id>/control`、`GET /api/exceptions`、`GET /api/reports/dispatch`。

### 录像与数据飞轮

- 工位录像设置：`backend/app/station/recording.py`，提供“标准 / 省空间 / 高清”档位，写进工位配置的 `recording` 段，随“下发换型”到 Orin；录像本身在 Orin 上执行。
- 从 Orin 拉录像：`backend/app/video/edge_recordings.py`，按轮结果挑选（默认 NG、待复核全要，OK 轮抽 10%，前后各留 5 秒），下载到 `platform_data/recordings_inbox/<工位>/`，人在页面确认用途后再登记进录像登记表。
- 相关接口：`PUT /api/stations/<id>/recording`、`GET /api/recordings/settings`、`GET /api/recordings/orin`、`GET /api/recordings/inbox`、`POST /api/recordings/pull`、`POST /api/recordings/register`、`POST /api/recordings/run`。

## 历史数据必须保留

不得删除 `backend/data/`、`backend/examples/`、`backend/outputs/`、模型权重、草稿及以下历史归档：

- `platform_data/runs/`、`platform_data/regressions/`、`platform_data/facts/`、`platform_data/previews/`
- `data/truth/`、历史标注 CSV、回归集及诊断输出

PC 会读取这些历史数据做回放、真值评测和回归对比；原始视频和旧标注不得修改。

## 工作约定

- 业务标签、阈值、区域、判据、合规口径和是否发布由负责人决定，不要自行编造。
- 行尾 LF；Windows 写文件用 `newline="\n"` 或写字节。
- 视觉训练库延迟导入；不新增没有测试的模块。
- 修改前端画布源码后重新生成 `frontend/dist/`。
- 只做当前需求需要的变更，不擅自提交 Git。
- 历史研发过程、指标和决策见 [backend/docs/历史研发记录.md](backend/docs/历史研发记录.md)，其中旧命令和旧路径不代表当前可执行功能。
