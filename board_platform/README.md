# SOP 运营看板（board_platform）

运营端服务：工位配置、实时画面与事件、轮记录、合规率与节拍统计。看板只做展示——判定只读 Orin 内核的结果；它也不产生配置、不复核、不下发，工艺与工位绑定由 PC 发布和下发。

## 三端分工

- **Orin（`orin_edge/`）**：采集、推理、判定、本机看板，断网照常运行。
- **PC（`pc_platform/`）**：工序编排、换型配置、成对发布、工程离线验证（运行／回放／真值／回归），并把版本、工单和模型下发到 Orin。
- **看板（本目录）**：接收 Orin 上报（状态、事件、画面、轮记录、关键帧），显示与统计；工位屏显示 Orin 上报的实际上线版本。

## 启动

```powershell
# 在 board_platform/ 下执行（Python 环境可复用 pc_platform/.venv，或按 requirements-board.txt 自建）
..\pc_platform\.venv\Scripts\python.exe serve.py
# 接收 Orin 上报（局域网内）
..\pc_platform\.venv\Scripts\python.exe serve.py --host 0.0.0.0
```

默认地址 `http://127.0.0.1:8766/`。页面为静态文件 `frontend/board.html`，默认进入工位屏：

- 工位屏 `/board.html#/station/station40`
- 总览 `/board.html#/overview`
- 合规 `/board.html#/quality`
- 节拍 `/board.html#/takt`
- 追溯 `/board.html#/cycles`

参数与环境变量：

| 项 | 说明 |
| --- | --- |
| `--host` / `--port` | 默认 `127.0.0.1:8766`；接 Orin 上报用 `0.0.0.0` |
| `--configs` | 已发布配置根目录（默认 `config/`） |
| `--data` | 看板数据目录（默认 `platform_data/`） |
| `--pc-url` | PC 工程端地址，只用于右上角“工程端”跳转和回放链接；默认按访问主机推导 `:8767` |
| `SOP_EDGE_TOKEN` | 与 Orin 共享的 Bearer 令牌（接收上报） |
| `SOP_PC_URL` | 同 `--pc-url`，便于用环境变量配置 |

## 下发到 Orin（换型、工单、模型）

下发入口只在 PC 工程端：`更多 → 工位、工单与模型下发`。PC 按自己的 `--edge` 把已发布版本发到 Orin 的 `POST /api/edge/stations/<工位>/config`，工单发到 `/workorder`，权重发到 `/models`。看板不参与下发，也不保存 Orin 的下发地址。

看板工位屏显示的版本来自两个地方：

1. Orin 在线时，用它在状态心跳里上报的 `deploy`，即 Orin 实际运行的版本。
2. Orin 未连接或旧版未上报时，退回看板工位文件里的 `deploy`。

Orin 用 `BOARD_PLATFORM_URL` 指向看板的 8766 端口上报。

## 数据与配置

- `config/recipes/<id>/v<n>.json`、`config/bindings/<id>/v<n>.json`：已发布版本（只读副本；发布在 PC）。
- `config/stations/<id>.json`：工位配置（视频源、上线版本、轮切分、runtime、班次）。
- `config/atoms/library.v1.json`：动作库，用于把检查项讲成“要做什么”。
- `config/recognition/primitives.v1.json`：识别原语参数。
- `platform_data/stations/<工位>/`：`cycles.jsonl`（live／replay）、`keyframes/<轮>/`。不入库。

## 前端打包

页面与打包产物已入库，运行时不需要 Node。改了 `frontend/canvas/src/board/` 后：

```powershell
cd frontend/canvas
npm install
npm run build   # esbuild → ../board.bundle.js
```

## 测试

```powershell
cd backend
..\..\pc_platform\.venv\Scripts\python.exe -m unittest discover -s tests
```

覆盖：工位配置校验、轮记录接收与去重、统计口径、Orin 上报接收（令牌、JPEG、关键帧）。

## 约束

- 判定只在 `orin_edge/edge/core/kernel.py`；看板只读 Orin 报来的结果，不重算、不改判。
- 不编造业务阈值；标准耗时等没有数据就留空。
- 不生成也不接收合成演示轮（只接受 `source=live|replay`）。
- 行尾 LF、UTF-8 无 BOM。
