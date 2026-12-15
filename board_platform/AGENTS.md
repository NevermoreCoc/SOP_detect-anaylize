# AGENTS.md：运营看板项目说明

本文件给在本仓库工作的 AI agent 读。给人看的简版在 [README.md](README.md)。
截至 2026-12-13：目录已按 `orin_edge` 的领域包结构重排，入口在 `board_platform/serve.py`。

## 1. 项目一句话

运营端看板服务：显示工位实时状态与画面、接收 Orin 上报的轮记录、做合规／节拍统计。**看板只做展示**（设计.md 4.3、6.3）：判定只来自 Orin 的内核结果，工艺与工位绑定由 PC 发布并下发。看板不判定、不复核、不出配置、不下发、不造演示数据；唯一的写入是接收 PC 下发的工位配置与已发布版本。

三端分工：

- `orin_edge/`（同级）：采集、推理、按内核判定、推流与上报，断网独立运行。
- `pc_platform/`（同级）：工序编排、换型配置、成对发布、工程离线验证、工单与模型下发。
- 本目录：Orin 上报的落盘与展示、合规与节拍统计；工位屏显示 Orin 上报的实际版本。

## 2. 工作规则

- 判定只在 `orin_edge/edge/core/kernel.py`；看板只读 Orin 报来的 `kernelStatus`／`result`，不在本地重算、不改判。
- 不编造业务值（标准耗时、阈值、合规口径）。口径改动要先问负责人。
- 不生成演示／合成数据：看板没有合成轮，也不接收 `source=synthetic`。
- 行尾 LF、UTF-8 无 BOM；写文件用 `newline='\n'` 或 `write_bytes`。
- Python 唯一实现；不要在前端重算判定。

## 3. 环境与命令

Python 环境可复用 `..\pc_platform\.venv`，或按 `backend/requirements-board.txt` 自建（只需 fastapi／uvicorn）。Node 只在改前端源码时需要。

```powershell
cd board_platform
# 看板服务，http://127.0.0.1:8766/
..\pc_platform\.venv\Scripts\python.exe serve.py
# 接收 Orin 上报（局域网）：令牌从 SOP_EDGE_TOKEN 读，PC 地址从 SOP_PC_URL 读
..\pc_platform\.venv\Scripts\python.exe serve.py --host 0.0.0.0
# 测试
cd backend; ..\..\pc_platform\.venv\Scripts\python.exe -m unittest discover -s tests
# 前端打包（改了 frontend/canvas/src/board 后）
cd ..\frontend\canvas; npm install; npm run build
```

## 4. 代码地图

| 文件 | 作用 |
| --- | --- |
| `serve.py` | FastAPI 入口，端口 8766；`--configs`／`--data`／`--pc-url`（工程端跳转地址，默认按访问主机推导 :8767） |
| `backend/board/api.py` | `/api/board/...`：工位、轮记录、统计、总览、关键帧、SSE／MJPEG |
| `backend/board/storage.py` | `platform_data/` 路径与 JSONL 读取 |
| `backend/board/core/config.py` | 已发布工艺／工位绑定的只读读取（`config/recipes`、`config/bindings`） |
| `backend/board/core/paths.py` | 项目根与数据目录 |
| `backend/board/records/cycles.py` | 轮记录 `sop.cycle.v1`：追加、去重接收、读取、关键帧目录 |
| `backend/board/records/stats.py` | 合规率（按轮，待复核不进分母）、步骤排行、耗时分布、趋势 |
| `backend/board/reporting/receiver.py` | 接收 Orin 的状态／事件／画面／轮记录／关键帧，并给页面连接状态 |
| `backend/board/reporting/api.py` | `/api/edge/...` 上报接口（Bearer 令牌） |
| `backend/board/reporting/events.py` | 线程安全事件扇出（SSE、MJPEG） |
| `backend/board/station/stations.py` | 工位配置 `sop.station.v1`：读取、校验、上线版本、班次、相机账号；`save` 只由 PC 下发调用 |
| `backend/board/station/deploy.py` | 接收 PC 下发的工位与已发布版本：版本文件只增不改，工位不存在时按模板创建 |
| `config/{recipes,bindings,stations}/` | 已发布配置的只读副本与工位配置 |
| `frontend/board.html`、`board.css`、`board.bundle.js` | 看板页面与打包产物（入库） |
| `frontend/canvas/src/board/` | React 源码（`index`、`live_pages`、`report_pages`、`common`、`api`、`charts`），`npm run build` 输出 `../board.bundle.js` |

## 5. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/board/config` | 工程端地址（只用于跳转与回放链接） |
| GET | `/api/board/stations`、`/api/board/stations/<工位>` | 工位及校验、实时状态 |
| GET | `/api/board/stations/<工位>/cycles`、`/cycles/<轮>` | 轮记录与筛选 |
| GET | `/api/board/stations/<工位>/summary`、`/api/board/overview` | 统计与总览 |
| GET | `/api/board/stations/<工位>/cycles/<轮>/keyframes/<名>` | 关键帧图片 |
| GET | `/api/board/stations/<工位>/live`、`/events`、`/preview.jpg`、`/preview.mjpg` | 实时状态、SSE 与画面 |
| POST | `/api/board/stations/<工位>/config` | PC 下发工位：工艺、绑定与工位模板，落盘后页面即可列出该工位 |
| POST | `/api/edge/stations/<工位>/{status,events,preview.jpg,cycles/<轮>,cycles/<轮>/keyframes/<名>}` | Orin 上报，需 `Authorization: Bearer $SOP_EDGE_TOKEN` |

没有复核、演示轮、改上线版本与启停／换轮的接口：这些都归 Orin（运行）或 PC（下发）；页面只能通过 PC 下发来增加或更新工位。

## 6. 数据

`platform_data/stations/<工位>/`（不入库）：

- `cycles.jsonl`：live 与 replay 轮，按 `id` 去重接收（同内容重试无害，内容不同报冲突）。
- `keyframes/<轮>/`：证据帧。

`config/{recipes,bindings,stations}/`（入库的只读副本）：由 PC 下发更新——工艺与绑定版本只增不改，工位文件按上线指针改写；看板自己不发布、不改配置。

## 7. 测试

`backend/tests/`：`test_board_data.py`（工位、轮记录、统计、页面接口）、`test_board_edge.py`（上报接收、令牌、去重、关键帧）。全部用 `unittest`，不依赖真实 Orin。

## 8. 坑

- 看板的 `/api/board` 只在本目录；Orin 自己提供的是 `/api/edge`（工位、工单、模型、实时）。改协议时两边要同步。
- 下发在 PC 工程端完成；看板工位屏优先显示 Orin 状态里的 `deploy`，未连接时退回工位文件。不要在看板加下发入口。
- Orin 上报的轮记录只接受 `source=live|replay` 且 `kernelStatus` 与 `result` 一致；看板不重新判定。
- 关键帧必须已在轮记录的 `keyframes` 里登记，否则拒收。
- 前端打包产物入库，改源码后要重新 `npm run build`，否则页面仍是旧逻辑。
