# config：视频流服务怎么读配置

本服务**不单独维护配置**：默认读取检测服务（`../orin_edge`）的同一份配置，保证两个服务看到相同的
工位、视频源、录像参数和相机凭据。

| 来源 | 内容 | 谁维护 |
| --- | --- | --- |
| `<edge-root>/config/pushed/stations/*.json` | 工位视频源、`recording` 段、`runtime.previewFps/previewWidth/reconnectS` | PC 下发到检测服务，本服务只读 |
| `<edge-root>/config/local/.env` | 看板地址 `SERVER_BOARD_URL`、录像目录 `RECORDING_DIR` 等、相机凭据 `HIK_*`、令牌 `SOP_EDGE_TOKEN` | 现场人工维护 |

`serve.py` 用 `--edge-root` 指定检测服务根目录（默认 `../orin_edge`），并在导入设置前把
`VIDEO_ENV` 指向 `<edge-root>/config/local/.env`。本服务自己的监听地址与端口不读 `SERVER_HOST/SERVER_PORT`
（那是检测服务的 8780），而用 `--host/--port` 或环境变量 `VIDEO_HOST/VIDEO_PORT`，默认 8781。

`config/local/` 只放本服务可选的独立覆盖文件；一般不需要。不要把真实凭据提交到 git。
