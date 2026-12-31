# Orin 工位端部署

Orin 上只跑**实时识别**（根目录 `serve.py`）；工序编排、训练、回归、真值修正留在 PC 的工程端（用户 2026-11-19 决定）。相机是海康，经 RTSP 接入。

`deploy/orin/` 只保留环境检查（`check_env.py`）；取流验证 `probe_stream.py` 随相机归视频流服务项目 `../orin_video/deploy/`；导出引擎、远程更新/回滚、整机备份、系统加固等工具已移到 `edge/tools/`。

> 状态（2026-12-13）：以下脚本和步骤在 PC 上写成并通过单元测试，**尚未在 Orin 实机上跑过**。第一次部署请按顺序执行，每步的检查结果有问题就停下来反馈。JetPack 版本未确定，按 JetPack 6 写，`check_env.py` 会报出实际版本。

## 1. 准备系统（需要管理员，自己执行）

1. 刷 JetPack 6（Ubuntu 22.04、Python 3.10）。JetPack 5 也能用，但 Python 是 3.8，需确认各包有对应版本。
2. 性能模式（会改系统电源设置，按现场要求决定）：`sudo nvpmodel -m 0`，`sudo jetson_clocks`。
3. 确认自带组件：`dpkg -l | grep -E "nvidia-l4t-gstreamer|tensorrt"`，`gst-inspect-1.0 nvv4l2decoder`。
4. Orin 与相机在同一网段；看板端口 8780 对产线局域网开放。

## 2. 代码与 Python 环境

```bash
sudo mkdir -p /opt/orin_edge && sudo chown $USER /opt/orin_edge
git clone <仓库地址> /opt/orin_edge     # 或从 PC 拷贝
cd /opt/orin_edge
python3 -m venv --system-site-packages .venv   # 让虚拟环境用 JetPack 自带的 OpenCV（含 GStreamer）和 TensorRT
. .venv/bin/activate
```

- **PyTorch**：不要从 PyPI 装（aarch64 上是 CPU 版）。按 NVIDIA「PyTorch for Jetson」或 Ultralytics「NVIDIA Jetson」指南，安装与 JetPack 版本匹配的 torch / torchvision 轮子。
- 其他包：`pip install -r requirements.txt`（旧的 `deploy/orin/requirements-edge.txt` 仍可用，已转指根目录清单），然后
  `pip uninstall -y opencv-python opencv-contrib-python opencv-python-headless`（ultralytics、mediapipe 会顺带装 pip 版 OpenCV，它没有 GStreamer，会挡住系统自带的）。
- mediapipe 0.10.14 是否有对应 Python 版本的 aarch64 轮子需在设备上确认；没有时告诉我，再看替代方案（手部关键点换成 GPU 上的姿态模型等）。

检查：

```bash
python deploy/orin/check_env.py
```

全部打勾再继续。重点：「OpenCV + GStreamer」须为“有”，「PyTorch CUDA」须为“可用”。

## 3. 同步配置和模型

Orin 需要与 PC 一致的配置：`config/pushed/`（PC 端下发 / 维护，本机不要手工改：`published/` 已发布工艺与绑定、`stations/` 工位指针与配置、`vocabulary.json` 共用词表、`video_registry.json` 录像登记）以及本机启动参数 `config/local/.env`，还有工位绑定里登记的模型权重（`models/pt/.../weights/last.pt`，不在 git 里，需另行拷贝；指纹不一致会拒绝加载）。在 PC 上发布新版本后，`git pull` 或重新拷贝 `config/pushed/` 这些文件，再通过看板或 PC 调用 `POST /api/edge/stations/<工位>/live/reload`（或 restart 服务）。

也可以让 PC 直接下发（换型、工单、模型都不用手工拷）：`POST /api/edge/stations/<工位>/config`（工艺 + 绑定，版本只增不改）、`/workorder`（工单）、`/models`（`.pt`，本机转 engine）。Orin 收到后校验、上线、记一条上线记录并重载该工位；工位自己的视频源和 runtime 仍留在本机，PC 不在线时照旧按本地版本运行。接口清单见根目录 [AGENTS.md](../../AGENTS.md)。

## 4. 生成 TensorRT 引擎（在 Orin 上执行）

```bash
python edge/tools/export_engines.py --station station40 --dry-run   # 先看要导出哪些模型
python edge/tools/export_engines.py --station station40
```

引擎只能在构建它的那台设备（同一 GPU、同一 TensorRT 版本）上用，不要从别处拷。脚本最后打印的 `runtime` 字段合并进 `config/pushed/stations/station40.json`（`runtime.engines` 是唯一由本机自动回填的部分），例如：

```json
"runtime": {"sampleIntervalS": 0.1, "judgeEveryS": 1.0, "device": "cuda:0",
            "engines": {"parts": "models/engines/oil-tank-station40-reference-v4/parts.engine", "...": "..."}}
```

引擎的指纹会写进每条轮记录（`runtime.engineSha256`）。MediaPipe 手部模型仍在 CPU 上运行。

## 5. 接入海康相机

1. 在相机网页里确认码流：主码流 `/Streaming/Channels/101`，子码流 `102`；编码 H.264 或 H.265。识别用 1080p 左右即可，高分辨率主码流会增加解码和缩放开销。
2. 账号密码写入 `config/local/.env` 的 `HIK_STATION40_USER` / `HIK_STATION40_PASSWORD`（`chmod 600` 且服务账号可读），**不要写进工位配置或命令行**。
3. 在 PC 端工位配置里把 `source` 改为以下内容后重新下发（对应本机 `config/pushed/stations/station40.json` 的 `source`；按约定本机不要手工改 `config/pushed/`）：

```json
"source": {"kind": "rtsp", "url": "rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101",
           "credentials": "HIK_STATION40", "codec": "h264", "transport": "tcp", "decoder": "auto"}
```

H.265 相机写 `"codec": "h265"`。`decoder: auto` 在 Jetson 上用 GStreamer 硬件解码，其他机器用 FFmpeg。

4. 测试（读取 `config/local/.env` 里的账号）：

```bash
set -a; . config/local/.env; set +a
python ../orin_video/deploy/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
```

看解码方式是否为 `gstreamer-nv`、帧率是否接近相机设置、快照画面是否是工位全景。

## 5.1 接入 USB 摄像头（UVC）

USB 摄像头免驱，走 Linux 的 V4L2。先用 `ls /dev/video*` 确认设备号，把工位 `source` 改为：

```json
"source": {"kind": "usb", "device": 0, "width": 1280, "height": 720, "fps": 30, "fourcc": "MJPG"}
```

`device` 可以写序号 `0`（即 `/dev/video0`，多摄像头时按实际设备号填）或 `/dev/videoN` 路径；
`width`、`height`、`fps`、`fourcc` 都可省略，省略时用相机默认格式。1080p 高帧率的 UVC 相机
通常要写 `"fourcc": "MJPG"` 才能给满帧率（YUYV 未压缩在 USB 带宽下会被压到几帧）。
运行服务的账号要能读设备：一般加入 `video` 组（`sudo usermod -aG video $USER`，重新登录生效）。

测试：

```bash
python ../orin_video/deploy/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
```

USB 工位打印“解码方式：v4l2”，看分辨率、帧率是否符合预期、快照是否是工位全景。

## 5.2 接入海康 USB3 Vision 工业相机（MV-CS050-10UC，MVS SDK）

USB3 Vision（GenICam）相机**不是 UVC**，`/dev/video*` 与 V4L2 都用不上，必须装海康 MVS SDK：

1. 在 Orin 上安装 MVS（本机已装 5.1.1，位于 `/opt/MVS`，含 aarch64 的 Python 封装）。
   SDK 不在默认位置时设 `MVCAM_SDK_PATH`；服务进程会自动设置 `MVCAM_COMMON_RUNENV`。
2. 相机接 Orin 的 **USB3 口**（蓝色口，别经 USB2 hub）。确认能枚举：
   ```bash
   ls /opt/MVS/bin/MVS.sh          # 图形客户端，可先看相机是否在线
   ```
   运行服务的账号需要对相机有访问权限（MVS 安装时带的 udev 规则；被 MVS 客户端占用时打不开）。
3. 把工位 `source` 改为（`serial` 是相机序列号，多台相机时必填）：
   ```json
   "source": {"kind": "mvs", "serial": "DA9810489",
              "exposureAuto": "continuous", "gainAuto": "continuous"}
   ```
   曝光/增益两种用法：
   - `exposureAuto` / `gainAuto` 取 `off`、`once`、`continuous`。画面偏暗时先用 `continuous`
     让相机自动拉亮（自动模式开启时不会写固定值）；
   - 稳定后在 `probe_stream` 结束时看“相机参数：exposureUs=…，gain=…”回读值，再把配置改成
     `"exposureAuto": "off", "exposureUs": <回读值>, "gainAuto": "off", "gain": <回读值>`，
     避免生产过程中亮度漂移。
   还可选 `width`、`height`（注意是 **ROI 裁剪**，不是缩放）、`fps`；不写就用相机默认值。
   像素格式固定请求 BGR8（SDK 主机侧转换）。
4. 测试：
   ```bash
   python ../orin_video/deploy/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
   ```
   正常会打印“识别到：MV-CS050-10UC（序列号）”“解码方式：mvs”以及分辨率/帧率/相机参数。

注意：MVS 的服务和我们的进程不能同时打开同一台相机（独占访问）；用 MVS 客户端调完参数后要关掉它。

## 6. 启动服务

先手动跑一次（`config/local/.env` 同时提供启动参数、相机凭据与 `SOP_EDGE_TOKEN`）：

```bash
set -a; . config/local/.env; set +a
python serve.py
```

启动参数、相机账号与令牌统一写在 `config/local/.env`，例如：

```dotenv
SERVER_HOST=0.0.0.0
SERVER_PORT=8780
SERVER_BOARD_URL=http://192.168.1.10:8766
SERVER_AUTOSTART=station40
HIK_STATION40_USER=admin
HIK_STATION40_PASSWORD=
SOP_EDGE_TOKEN=
```

`SERVER_BOARD_URL` 指向看板服务（不是 PC 工程平台，端口 8766），`SOP_EDGE_TOKEN` 与看板环境变量保持一致。systemd 单元用 `EnvironmentFile=/opt/orin_edge/config/local/.env` 把整份文件注入进程环境，`serve.py` 也从同一文件读取启动参数；改完执行 `sudo systemctl restart sop-orin` 即可生效，不需要改 systemd 单元。文件内含密码与令牌：`chmod 600 config/local/.env` 并保证服务账号（`User=sop`）可读，不要提交真实凭据。命令行仍可逐项覆盖（例如临时调试 `python serve.py --port 8780`）。旧变量 `BOARD_PLATFORM_URL`（及更早的 `PC_PLATFORM_URL`）已废弃；`/etc/sop-board.env` 不再使用，可删除旧文件，把其中内容并入 `config/local/.env` 即可。Orin 主动上报运行状态、实时事件、JPEG 画面、轮记录和关键帧，断网时后台重试；状态心跳独立发送，单个事件失败不会让看板误判为断连。看板或 PC 重启都不会停止 Orin 的实时识别。

看板与 PC 平台各自独立部署（不在本仓库）：看板接收 Orin 上报并显示，PC 负责编排、下发与汇总。Orin 只需要能访问看板地址；PC 调用 Orin 的 `POST /api/edge/stations/<id>/config`、`/workorder`、`/models`、`/control` 即可，无需在 Orin 上调用 PC 接口。

看板页面与工位屏由看板端部署，本仓库不提供页面；Orin 只提供 `preview.jpg` / `.mjpg` 视频与 `/api/edge/stations/<工位>/ws`（或 `/events`）结构化结果。

确认正常后装成服务（开机自启、退出自动重启）：

```bash
sudo cp sop-orin.service /etc/systemd/system/   # 先按实际修改 User 和路径；启动参数在 config/local/.env
# 视频流服务是独立项目 ../orin_video，单元在 ../orin_video/sop-orin-video.service（端口 8781，独占相机与录像）
sudo cp ../orin_video/sop-orin-video.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now sop-orin sop-orin-video
journalctl -u sop-orin -f
```

## 6.1 远程更新与回滚（PC 一键）

上线后不要再手工拷代码。在 PC 的 `orin_edge/` 里提交后执行（需要 PC 能免密 ssh 到 Orin）：

```bash
python edge/tools/push_update.py push --host cdjg@<Orin 地址> --dry-run   # 先看会改哪些文件
python edge/tools/push_update.py push --host cdjg@<Orin 地址>
python edge/tools/push_update.py status --host cdjg@<Orin 地址>           # 现场版本、正在运行的版本、备份
python edge/tools/push_update.py rollback --host cdjg@<Orin 地址>         # 回滚最近一次成功的更新
```

- 只发布**已提交**的代码（`orin_edge/` 有未提交改动就拒绝），发布包是 `git archive HEAD` 加一个 `VERSION.json`（提交号与文件清单）。
- Orin 上的 `edge/tools/apply_update.py` 依次：预检（在临时目录里叠上本机配置跑全部单测，不过就不动现场）→ 备份将被覆盖或删除的文件 → 替换 → 结束服务主进程让 systemd（`Restart=always`）用新代码拉起 → 健康检查（`GET /api/edge/version` 报出新提交号，且更新前在跑的工位恢复 `running`，默认等 180 秒）→ 不健康就自动回滚并再次重启。全程不需要 sudo。
- 本机配置 `config/local/.env` 与现场工位配置 `config/pushed/stations/` 已存在就不覆盖；已发布配置 `config/pushed/published/` 只增不改，同名不同内容会中止更新；PC 维护的非版本化配置 `config/pushed/vocabulary.json`、`config/pushed/video_registry.json` 按发布包覆盖；`platform_data/`、`models/engines/`、`examples/` 不碰；上次发布有、这次没有的代码文件会删掉，手工放的文件不动。
- 备份和锁在 Orin 的 `~/orin_edge_releases/`，保留最近 10 份。`sop-orin.service` 有变化时脚本只提示，`/etc/systemd/system` 下的单元仍要人工 sudo 更新。
- 默认路径按现场这台 Orin：代码 `/home/cdjg/Desktop/orin_edge`、Python `/home/cdjg/miniforge3/envs/orin_py38/bin/python`，不同时用 `--target`、`--python` 指定。

## 6.2 整机备份（PC 一键拉取）

从 PC 通过 `ssh + tar` 流式把 Orin 的现场配置、模型与引擎、`platform_data/`、可读系统配置及 conda/pip/dpkg/MVS 清单拉回 PC（放在 git 仓库外），生成 `MANIFEST.json`、`SHA256SUMS.txt` 与恢复说明 `RESTORE.md`；录像文件（`*.mkv` 等）不会打包：

```bash
python edge/tools/backup_orin.py --host cdjg@192.168.55.1 --dest D:\orin_backup\20261217 --dry-run
python edge/tools/backup_orin.py --host cdjg@192.168.55.1 --dest D:\orin_backup\20261217
python edge/tools/backup_orin.py --dest D:\orin_backup\20261217 --verify-only
```

- `config/local/.env`（含相机凭据与令牌）随状态包自动备份，备份目录请妥善保管；只有 `root` 能读的 `/etc/NetworkManager/system-connections/` 需由用户在 Orin 上按生成的 `RESTORE.md` 手工 `sudo` 导出，切勿提交到 git。
- eMMC 整盘镜像恢复步骤同样记录在 `RESTORE.md`（需 x86_64 Ubuntu 主机配合 Force Recovery 模式）。

## 6.3 系统加固脚本（sudo）

上线前需 root 权限的系统加固项（B8 时间同步/RTC 诊断、B10 journald 滚动持久化 `500M`、B7 `RuntimeWatchdogSec=120s` 与 `sop-orin` 服务 `WatchdogSec=120` drop-in、清理 `/mnt/nvme/orin_edge` 空目录）收在 `edge/tools/harden_system.sh`，支持 `--dry-run` 预览与分步开关：

```bash
bash edge/tools/harden_system.sh --dry-run
sudo bash edge/tools/harden_system.sh                      # 不含 --ntp-server 时保留空 NTP 并提醒补填
sudo bash edge/tools/harden_system.sh --ntp-server <IP>    # 补填厂内 NTP 或看板服务器地址
```

- **B11（海康 GigE 驱动卸载）默认关闭**：只有现场接上 USB3 相机时才加 `--disable-mvs-gige` 执行，并在执行后立刻运行 `probe_stream.py` 验证取流正常。

## 7. 数据

- 轮记录、上线记录、关键帧都在 `platform_data/stations/<工位>/`（不在 git 里）。配置 `config/local/.env` 的 `SERVER_BOARD_URL` 后轮记录和关键帧会自动推送到看板的同一数据目录，重复推送同一条记录不会产生重复轮次。复核与合规统计在看板/PC 侧完成。
- 关键帧每轮约十几张、每张几十 KB；长期运行需按天清理或归档（暂未自动清理）。

## 8. 已知事项

- 现在的识别证据多为候选级，且识别结果里没有“空闲”证据，内核会把大多数轮判为**待复核**（与 PC 离线运行一致），合规率分母会很小。这需要后续提高证据等级（验收模型）或决定可容忍的未观测间隔（`max_tolerated_gap_s`），属于业务决定。
- 实时模式下 MediaPipe 只在采样帧上运行（默认每秒 10 次），离线提取是逐帧运行，手部结果会有细微差别。
- PC（i5-12500，CPU）实测：每秒约 7.5～10 次采样，每次判定 0.1～0.25 秒，随一轮变长而增加。Orin 上检测模型走 TensorRT 应更快，但 MediaPipe 和判定在 ARM CPU 上可能更慢，需实测；跟不上时会丢帧（采样间隔变大），状态里的“帧/秒”会显示实际速率。
- **录像硬编插件加载失败**：日志出现 `Failed to load plugin ... libGLdispatch.so.0: cannot allocate memory in static TLS block`，随后 `no element "nvvidconv"`，是因为进程先加载了 torch/TensorRT，静态 TLS 用尽后再 dlopen GStreamer 插件失败。systemd 单元已设 `LD_PRELOAD=/usr/lib/aarch64-linux-gnu/libGLdispatch.so.0`；手动运行 `serve.py` 时先 `export LD_PRELOAD=/usr/lib/aarch64-linux-gnu/libGLdispatch.so.0`。没修好时 `backend=auto` 会自动退回 OpenCV 软件编码，录像仍能落盘（CPU 占用更高、码率不可控），`segments.jsonl` 里的 `backend` 字段可确认实际用了哪种。
