# 油箱装配 SOP · Orin 视频流服务（orin_video）

本仓库只做 Jetson AGX Orin 视频流服务：独占相机取流（RTSP / MVS / USB）→ 向看板推送原始画面 → 按工位配置录像落盘 → 通过本机接口把最新画面供给检测服务。识别、判定、轮记录、看板页面与 PC 平台都不在这里。

断网照常运行；看板不可达时只停推流，相机与录像继续。

参考文档：检测服务见 `../orin_edge/AGENTS.md`；配置见 `config/README.md`；设计说明见 `../设计.md`。

## 启动与常用命令

入口是 `serve.py`，内部用 `uvicorn.run` 启动，默认端口 8781（检测服务是 8780）。配置默认读检测服务那一份：`--edge-root` 指向 `../orin_edge`，即 `config/local/.env` 与 `config/pushed/stations/*.json` 只维护一份。

```bash
# 安装依赖（Jetson 上先装 JetPack 自带的 OpenCV/MVS SDK）
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
pip install -r requirements.txt

# 启动（默认 0.0.0.0:8781，配置与录像目录取 ../orin_edge）
python serve.py
python serve.py --edge-root /opt/orin_edge --board-url http://<看板地址>:8766
python deploy/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg   # 取流验证

# 单元测试
python -m unittest discover -s tests
```

端口用 `--port` 或环境变量 `VIDEO_PORT`；监听地址用 `--host` 或 `VIDEO_HOST`。`.env` 里的 `SERVER_HOST/SERVER_PORT` 属于检测服务，本服务不读。

## 目录与代码地图

```
serve.py          进程入口：解析参数、指定共享配置并启动 uvicorn
requirements.txt  Python 依赖
config/
  README.md       与检测服务共用配置的说明
  local/          可选的本机覆盖（一般不用）
video/
  main.py         应用装配、异常映射、生命周期
  api.py          /api/video：帧服务、工位状态、录像列表与下载
  service.py      VideoService 与 StationWorker：按工位起停取流、推流、供帧
  camera.py       RTSP / USB / MVS 相机源与 LatestFrame
  mvs_camera.py   海康 MVS SDK 封装
  recorder.py     工位录像（按墙钟切段、逐帧时间、配额清理）
  frames.py       帧信箱与按需 JPEG 编码缓存
  push.py         向看板推送原始画面（video.jpg）
  protocol.py     HTTP 上报协议
  settings.py     读取共享 .env（解析、默认值、校验）
  stations.py     只读取工位配置、校验视频源与录像段、拼 RTSP 地址
  storage.py      JSON / JSONL 读写
  paths.py        本项目根目录
deploy/
  probe_stream.py 取流验证与快照
tests/            单元测试
sop-orin-video.service systemd 单元
```

## 接口

| 用途 | 接口 | 说明 |
| --- | --- | --- |
| 取帧 | `GET /api/video/stations/<id>/frame.jpg?after=&timeout=&width=` | 长轮询返回最新 JPEG；响应头 `X-Frame-No`、`X-Frame-Time`、`X-Wall-Time` 供检测服务推进采样 |
| 工位状态 | `GET /api/video/stations/<id>` | 相机/录像状态、帧号、推流情况 |
| 工位列表 | `GET /api/video/stations` | 所有工位状态 |
| 录像列表 | `GET /api/video/stations/<id>/recordings?start=&end=` | 已收尾的录像段（令牌保护） |
| 录像下载 | `GET /api/video/stations/<id>/recordings/<文件名>` | `.mkv` 或 `.frames.csv`，支持 Range（令牌保护） |
| 版本 | `GET /api/video/version` | 本服务发布版本 |

录像接口的令牌取环境变量 `SOP_EDGE_TOKEN`（与检测服务同一个）；相机凭据取共享 `.env` 的 `HIK_*_USER`/`HIK_*_PASSWORD` 或 `platform_data/stations/<工位>/secrets.json`。

## 运行规则

- 相机只能被一个进程打开：本服务全程持有相机，检测服务不得再打开相机，只从帧接口取画面。
- 工位配置为 `file`（录像回放）时不占相机：看板本机播放录像，检测服务直接读文件识别。
- 工位配置或录像参数变化（PC 重新下发）后，下一次扫描（约 1 秒）自动重建对应工位 worker。
- 工位 worker 的取流/推流线程异常退出时，原因写在工位状态的 `error` 里，冷却 5 秒后自动重建，进程本身不退出。
- 录像编码跟不上时丢帧并计数，不阻塞取流与推流；录像盘未挂载或空间不足时只停录像，取流与识别照常，原因显示在状态里。
- 看板不可达时只记录推流失败，不退出进程；看板恢复后自动继续。

## 工作约定

- 新模块配单元测试；不需要视觉的逻辑与 cv2 分开导入。
- 行尾 LF；提交信息用中文；只做当前需求需要的变更，不擅自提交 Git。
- 不改检测服务的 `config/pushed/`：工位配置由 PC 下发，本服务只读。
