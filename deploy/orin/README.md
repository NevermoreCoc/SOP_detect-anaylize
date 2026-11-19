# 运营端部署到 AGX Orin

Orin 上只跑**实时识别和运营看板**（`prototype_sop/board/serve.py`）；工序编排、训练、回归、真值修正留在 PC 的工程端（用户 2026-11-19 决定）。相机是海康，经 RTSP 接入。

> 状态（2026-11-19）：以下脚本和步骤在 PC 上写成并通过单元测试，**尚未在 Orin 实机上跑过**。第一次部署请按顺序执行，每步的检查结果有问题就停下来反馈。JetPack 版本未确定，按 JetPack 6 写，`check_env.py` 会报出实际版本。

## 1. 准备系统（需要管理员，自己执行）

1. 刷 JetPack 6（Ubuntu 22.04、Python 3.10）。JetPack 5 也能用，但 Python 是 3.8，需确认各包有对应版本。
2. 性能模式（会改系统电源设置，按现场要求决定）：`sudo nvpmodel -m 0`，`sudo jetson_clocks`。
3. 确认自带组件：`dpkg -l | grep -E "nvidia-l4t-gstreamer|tensorrt"`，`gst-inspect-1.0 nvv4l2decoder`。
4. Orin 与相机在同一网段；看板端口 8780 对产线局域网开放。

## 2. 代码与 Python 环境

```bash
sudo mkdir -p /opt/hands_detection && sudo chown $USER /opt/hands_detection
git clone <仓库地址> /opt/hands_detection     # 或从 PC 拷贝
cd /opt/hands_detection
python3 -m venv --system-site-packages .venv   # 让虚拟环境用 JetPack 自带的 OpenCV（含 GStreamer）和 TensorRT
. .venv/bin/activate
```

- **PyTorch**：不要从 PyPI 装（aarch64 上是 CPU 版）。按 NVIDIA「PyTorch for Jetson」或 Ultralytics「NVIDIA Jetson」指南，安装与 JetPack 版本匹配的 torch / torchvision 轮子。
- 其他包：`pip install -r deploy/orin/requirements-edge.txt`，然后
  `pip uninstall -y opencv-python opencv-contrib-python opencv-python-headless`（ultralytics、mediapipe 会顺带装 pip 版 OpenCV，它没有 GStreamer，会挡住系统自带的）。
- mediapipe 0.10.14 是否有对应 Python 版本的 aarch64 轮子需在设备上确认；没有时告诉我，再看替代方案（手部关键点换成 GPU 上的姿态模型等）。

检查：

```bash
python deploy/orin/check_env.py
```

全部打勾再继续。重点：「OpenCV + GStreamer」须为“有”，「PyTorch CUDA」须为“可用”。

## 3. 同步配置和模型

Orin 需要与 PC 一致的：`prototype_sop/recipes/`、`prototype_sop/bindings/`、`prototype_sop/stations/`、`config/atoms/library.v1.json`，以及工位绑定里登记的模型权重（`outputs/.../weights/last.pt`，不在 git 里，需另行拷贝；指纹不一致会拒绝加载）。在 PC 上发布新版本后，`git pull` 或重新拷贝这些文件，再在看板上点“停止 / 开始实时识别”。

## 4. 生成 TensorRT 引擎（在 Orin 上执行）

```bash
python deploy/orin/export_engines.py --station station40 --dry-run   # 先看要导出哪些模型
python deploy/orin/export_engines.py --station station40
```

引擎只能在构建它的那台设备（同一 GPU、同一 TensorRT 版本）上用，不要从别处拷。脚本最后打印的 `runtime` 字段合并进 `prototype_sop/stations/station40.json`，例如：

```json
"runtime": {"sampleIntervalS": 0.1, "judgeEveryS": 1.0, "device": "cuda:0",
            "engines": {"parts": "outputs/engines/oil-tank-station40-reference-v3/parts.engine", "...": "..."}}
```

引擎的指纹会写进每条轮记录（`runtime.engineSha256`）。MediaPipe 手部模型仍在 CPU 上运行。

## 5. 接入海康相机

1. 在相机网页里确认码流：主码流 `/Streaming/Channels/101`，子码流 `102`；编码 H.264 或 H.265。识别用 1080p 左右即可，高分辨率主码流会增加解码和缩放开销。
2. 账号密码写入 `/etc/sop-board.env`（模板 `deploy/orin/sop-board.env.example`，`chmod 600`），**不要写进工位配置或命令行**。
3. 把 `prototype_sop/stations/station40.json` 的 `source` 改为：

```json
"source": {"kind": "rtsp", "url": "rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101",
           "credentials": "HIK_STATION40", "codec": "h264", "transport": "tcp", "decoder": "auto"}
```

H.265 相机写 `"codec": "h265"`。`decoder: auto` 在 Jetson 上用 GStreamer 硬件解码，其他机器用 FFmpeg。

4. 测试（读取 `/etc/sop-board.env` 里的账号）：

```bash
set -a; . /etc/sop-board.env; set +a
python deploy/orin/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
```

看解码方式是否为 `gstreamer-nv`、帧率是否接近相机设置、快照画面是否是工位全景。

## 6. 启动服务

先手动跑一次：

```bash
set -a; . /etc/sop-board.env; set +a
python -m prototype_sop.board.serve --host 0.0.0.0 --port 8780 --autostart station40
```

浏览器打开 `http://<Orin地址>:8780/board.html`。工位显示器用 `http://<Orin地址>:8780/board.html#/station/station40?kiosk=1`。

确认正常后装成服务（开机自启、退出自动重启）：

```bash
sudo cp deploy/orin/sop-board.service /etc/systemd/system/   # 先按实际修改 User、路径和 --autostart
sudo systemctl daemon-reload && sudo systemctl enable --now sop-board
journalctl -u sop-board -f
```

## 7. 数据

- 轮记录、复核、上线记录、关键帧都在 `platform_data/stations/<工位>/`（不在 git 里），定期备份或同步回 PC。
- 关键帧每轮约十几张、每张几十 KB；长期运行需按天清理或归档（暂未自动清理）。

## 8. 已知事项

- 现在的识别证据多为候选级，且识别结果里没有“空闲”证据，内核会把大多数轮判为**待复核**（与 PC 离线运行一致），合规率分母会很小。这需要后续提高证据等级（验收模型）或决定可容忍的未观测间隔（`max_tolerated_gap_s`），属于业务决定。
- 实时模式下 MediaPipe 只在采样帧上运行（默认每秒 10 次），离线提取是逐帧运行，手部结果会有细微差别。
- PC（i5-12500，CPU）实测：每秒约 7.5～10 次采样，每次判定 0.1～0.25 秒，随一轮变长而增加。Orin 上检测模型走 TensorRT 应更快，但 MediaPipe 和判定在 ARM CPU 上可能更慢，需实测；跟不上时会丢帧（采样间隔变大），状态里的“帧/秒”会显示实际速率。
