# PC 工艺管理平台：项目与工作约定

更新：2026-12-14。本文件是当前职责边界和开发约定。PC 既在本地执行识别/判定、录像离线运行、运行回放、真值评测、回归对比、规则试算、模型本地试跑与测速，也负责把已发布配置/工单/操作员/模型下发到 Orin，并做 Orin 连接、实时控制和下发留痕。两条链路并存，互不替代。

## 1. 三端职责

- **Orin（`../orin_edge/`）**：产线端采集、事实提取、视觉识别、规则识别、实时及离线判定、轮次结果、模型 engine 转换。断网也能独立运行。
- **PC（本目录）**：工艺与工位绑定编排、草稿和不可变版本、模型训练与登记、录像训练谱系；并在本地执行录像离线运行、运行回放、真值评测、回归对比、规则试算、模型本地试跑与测速；同时把已发布配置/工单/操作员/模型下发到 Orin，做 Orin 连接、实时控制、下发留痕和报表。
- **看板（`../board_platform/`）**：接收并展示 Orin 上报的轮次、状态、关键帧和统计。

PC 本地识别/判定的算法源码统一在 `backend/app/` 包内（`kernel.py`、`recognition/`、`analysis/`、`video/`、`runs/`）；与 Orin 是同一套算法的两处部署，不是重复实现。

## 2. 当前代码地图

```text
pc_platform/
├── serve.py                     # 服务入口
├── backend/
│   ├── app/                     # 唯一后端包，按功能分组分层
│   │   ├── api.py               # FastAPI 路由：编排发布 + 本地运行/回放/真值/回归/试算 + 模型试跑测速 + 工位下发与报表
│   │   ├── publish.py           # 草稿、成对发布、不可变版本
│   │   ├── configs.py           # 已发布配置读写、结构/引用检查、动作库、原语元数据
│   │   ├── kernel.py            # 判定内核（与 Orin 同源）
│   │   ├── requirements.py      # 要求校验
│   │   ├── storage.py           # 平台数据 Store（运行/回归/事实/预览/下发记录）
│   │   ├── protocol.py          # PC → Orin HTTP
│   │   ├── paths.py / project_config.py / utils.py
│   │   ├── runs/                # 运行闭环：pipeline、jobs、judgment、regression、compare
│   │   ├── models/              # 模型清单、训练信息、单帧试跑与登记
│   │   ├── recognition/         # 手部事实、识别原语、识别引擎
│   │   ├── analysis/            # 事实提取、流程分析、运行视图
│   │   ├── video/               # 录像登记、轮次切分、真值时间线、区域与轨道；edge_recordings 从 Orin 拉录像进待标注收件箱
│   │   ├── dataset/             # 数据集构建与标注
│   │   ├── training/            # 训练、调参、测速
│   │   ├── render/              # 评审视频渲染
│   │   ├── station/             # 工位、连接、换型、工单、模型下发、实时控制；recording 录像档位与设置
│   │   └── reporting/           # 下发留痕、异常与报表
│   ├── config/                  # 动作库和识别原语参数元数据
│   ├── app/recipes|bindings/    # 已发布不可变配置
│   ├── data|examples|outputs|platform_data/
│   └── tests/
└── frontend/
    ├── index.html、app.mjs
    ├── pages/                   # 编排、工位、训练任务、模型管理
    ├── models/                  # 纯前端管理逻辑
    ├── canvas/                  # React Flow 源码
    ├── dist/                    # 画布产物
    └── test/
```

本地识别/判定的算法源码见 `backend/app/`（`kernel.py`、`recognition/`、`analysis/`、`video/`）；`app/runs/` 负责任务队列（训练、测速 bench-model）与运行闭环，`app/models/` 负责模型清单、试跑与登记。

## 3. 已恢复的 PC 本地功能

2026-12-14 起，以下本地能力已恢复，与 Orin 产线执行链路并存（Orin 下发必须保留，不得删除）：

- **算法源码**：`backend/app/` 内的 `kernel.py`、`recognition/`、`analysis/`、`video/`、`runs/`、`models/`、`training/`，以及 `backend/` 根目录的 `1_data_collector.py`、`2_train_model.py`、`3_inference.py`、`video_review.py` 入口脚本。
- **后端接口**：`/api/runs*`、`/api/runs/{id}/truth`、`/api/regressions*`、`/api/regression/set`、`/api/compare`、`/api/evaluate`、`/api/simulate`、`/api/reference`、`/api/models/trial`、`/api/jobs*`（含 `bench-model` 测速）。
- **前端页面**：运行回放、真值评测、回归对比、规则试算、模型单帧试跑与测速（由 `frontend/` 提供，`serve.py` 挂载）。
- **模型本地试跑与测速**：训练脚本的 `predict` 命令和 `bench-model` 任务。

Orin 工位下发（`POST /api/stations/<id>/push`、`app/station/deploy.py` 及 edge/board 设置）是目录合并阶段新增、原始代码没有的能力，必须保留，不得随本地功能恢复而删除。

## 4. 发布与下发

1. 工艺与绑定编辑后自动保存到 `platform_data/drafts/`。
2. 发布时 PC 做完整校验：schema、标识、卡片/检查项、动作/角色/对象/模型引用、前置关系、数值结构，以及识别引擎的参数合法性。
3. 发布的版本写入 `backend/app/recipes|bindings/<id>/v<n>.json`，已有版本绝不覆盖。
4. 通过 `POST /api/stations/<id>/push` 下发。**Orin 接收时执行完整识别与判定配置校验**；校验失败则拒绝上线。
5. 同一页可下发工单、操作员和 `.pt` 权重；Orin 本机转换 engine。下发工位成功后同步配置到看板，看板失败只记录异常，不回滚 Orin。

## 5. 历史数据必须保留

不得删除 `backend/data/`、`backend/examples/`、`backend/outputs/`、模型权重、草稿及以下历史归档：

- `platform_data/runs/`、`platform_data/regressions/`、`platform_data/facts/`、`platform_data/previews/`；
- `data/truth/`、历史标注 CSV、回归集及诊断输出。

PC 现在会读取这些历史运行/真值/回归文件用于回放、真值评测与回归对比；原始视频和旧标注不得修改。

## 6. 环境与命令

Windows 10，Python 3.10，虚拟环境 `backend/.venv`。本地离线运行/回放需要 MediaPipe、PyTorch/Ultralytics 和 OpenCV；训练也使用 PyTorch/Ultralytics。注意：MediaPipe 的 C++ 资源加载器在 Windows 上无法解析含非 ASCII 字符（如中文）的路径，若项目路径含中文，手部事实提取会报 `hand_landmark_tracking_cpu.binarypb` 找不到——建议把项目放在纯 ASCII 路径，或单独为 mediapipe 资源做路径 workaround。

```powershell
# 启动 PC 管理服务（在 pc_platform/ 下）
.\backend\.venv\Scripts\python.exe serve.py
.\backend\.venv\Scripts\python.exe serve.py --host 0.0.0.0 --edge station40=http://<Orin地址>:8780 --board http://<看板地址>:8766

# 后端测试（在 backend/ 下）
.\.venv\Scripts\python.exe -m unittest discover -s tests

# 前端测试（在 pc_platform/ 下）
node --test frontend/test/*.test.mjs
cd frontend/canvas
npm test
npm run build
```

修改配置校验、模型管理、下发或本地识别/判定逻辑后，必须重启服务进程才能验证新代码。本地识别与判定是正式功能，可直接用于验收验证。

## 7. 开发约定

- 业务标签、阈值、区域、判据、合规口径和是否发布由总体把控人决定，不自行编造。
- 行尾 LF；Windows 写文件使用 `newline="\n"` 或写字节。
- 视觉训练库延迟导入；不新增无测试的模块。
- 修改前端画布源码后重新生成 `frontend/dist/`。
- 只做当前需求需要的变更，不擅自提交 Git。
- 历史研发过程、指标和决策见 [README.md](README.md)；其中旧命令和旧路径不代表当前可执行功能。
