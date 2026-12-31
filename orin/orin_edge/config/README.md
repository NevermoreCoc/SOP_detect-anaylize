# config：两类配置

`config/` 下只分两类，按“谁负责修改”区分：

| 目录 | 类别 | 谁改 | 本机能否手工改 |
| --- | --- | --- | --- |
| `pushed/` | PC 端下发 / 维护的配置 | PC 端修改后重新下发（或随 PC 发布包同步） | **不能**；本机改了会被下一次下发覆盖，也会与 PC 不一致 |
| `local/` | 项目启动参数与本机运行参数 | 现场人工调整 | **可以**；只影响本机，重启服务生效 |

## pushed/：PC 端下发，不允许本地修改

要改工艺、工位绑定、工位配置或词表，请在 PC 端修改后重新下发到 Orin；不要直接改这里的文件。写入途径只有 PC 下发（`POST /api/edge/stations/<id>/config`）和随 PC 发布包同步。

- `published/`：已发布的工艺（`recipes/`）与工位绑定（`bindings/`），版本只增不改；由 `POST /api/edge/stations/<id>/config`（`edge/station/deploy.py`）落盘，字段与版本历史见 `published/README.md`。
- `stations/`：工位配置（PC 下发的工位模板、上线版本指针、轮切分、录像等）；由 PC 下发合并写入，`runtime.engines` 由本机导出 engine 或 PC 下发时自动回填；字段说明见 `edge/station/stations.py`，录像段见 `../orin_video/video/recorder.py`。
- `vocabulary.json`：共用词表（动作库 `atoms`/`subjects` 与识别原语 `recognition`），由 PC 侧同步 / 随发布包更新，与 PC 侧保持一致，本机只读。
- `video_registry.json`：已登记录像（指纹、文件位置、所属相机来源与用途），登记在 PC 侧完成（对应 PC 端 `data/video_registry.json`），Orin 只读，随发布包更新。

## local/：项目启动参数，支持人工调整

同一份 `config/` 由两个服务共用：检测服务（`orin_edge/serve.py`，8780）读工位配置、工艺与词表；视频流服务（`orin_video/serve.py`，8781）用 `--edge-root ../orin_edge` 只读同一份 `config/pushed/stations/` 与 `config/local/.env`，负责相机取流、看板推流与录像，不再单独存一份配置。`.env` 里的 `SERVER_HOST`/`SERVER_PORT` 是检测服务的监听参数，视频流服务用 `VIDEO_HOST`/`VIDEO_PORT`（默认 8781）；`SERVER_VIDEO_URL` 是检测服务取帧用的视频流服务地址（默认 `http://127.0.0.1:8781`）。

- `.env`：本机启动参数、运行参数与凭据，每行一个 `KEY=VALUE`。
  - 启动/运行参数键名是「分组_参数」大写，例如 `SERVER_HOST`、`SERVER_PORT`、`SERVER_BOARD_URL`、`RECORDING_DIR`、`LIVE_KEYFRAME_EVERY_S`；列表用逗号分隔（如 `SERVER_AUTOSTART=station40`），`#` 开头为注释，值可用引号包住。只写要覆盖默认值的项，全部键名、默认值与逐项说明见 `edge/tools/settings.py` 的 `DEFAULTS` / `ENV_KEYS`；未知参数、重复键或类型不对启动时报错。
  - 凭据键：相机账号 `HIK_<工位>_USER` / `HIK_<工位>_PASSWORD` 与看板令牌 `SOP_EDGE_TOKEN`，由 systemd 的 `EnvironmentFile` 注入进程环境，`settings` 解析时跳过。文件内含密码与令牌，现场请 `chmod 600` 并保证服务账号可读，不要提交真实凭据。
  - 改完重启服务（`sudo systemctl restart sop-orin`）生效。
