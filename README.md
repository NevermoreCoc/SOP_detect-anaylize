# 手部动作与最小 SOP 分析

下一步先填写 [SOP填写表.md](SOP填写表.md)。实际 SOP 配置仍为待确认状态；示例使用虚构动作，不代表实际识别结果。

## 环境

MediaPipe 标注、LSTM 训练和推理统一使用项目根目录 `.venv`，RTMPose 保留独立环境。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

从任意工作目录启动脚本时，默认数据、配置和模型路径都按项目目录解析。编辑器默认配置已指向根目录 `.venv`；若编辑器缓存了之前的选择，可手动选择它。运行 RTMPose 子项目时应选择其 `.venv_rtm`。

## 已能运行的规则分析演示

```powershell
.\.venv\Scripts\python.exe sop_analysis.py --events examples/demo_events.csv --config examples/demo_sop.json --video synthetic_demo --start 0 --end 8 --output outputs/demo
```

报告包含 `report.md`、`report.json`、`timeline.csv`。演示输入是人工构造的动作时间表，仅验证规则和报告输出，不证明视频识别效果。

第一版规则：检查步骤是否出现、是否按顺序出现、是否重复，以及已设置的最短/最长时长。每个步骤使用不同标签；需区分同动作多次出现的 SOP 时应先明确步骤定义。出现未知/无手/低置信度或时间覆盖缺口时，整轮结果为 `INDETERMINATE`（证据不足），缺失步骤只能作为待复核提示。报告列出能回到原视频查看的时间范围。

## 新标注

```powershell
.\.venv\Scripts\python.exe 1_data_collector.py --video D:\sop_vibe\videos\input3.mp4
```

- 空格播放/暂停，数字键标注当前帧，A/D 前后帧，R 开关播放时自动录制，S 保存，Esc 保存退出。
- 暂停浏览、拖动进度条不会覆盖旧标签。
- 保存来源路径、原始帧号、视频时间、帧率、标签、左右手是否存在、手腕绝对位置和 126 维手形特征。
- 全部未检测到手时保存 `valid=0`，训练时排除并切断序列；并不把它当空闲。
- 新 CSV 采用 `annotation_*.csv` 命名，训练脚本只加载这个文件集合。
- 原来的两个 CSV 保留。它们没有时间/来源，无法可靠还原连续性，因此不进入新训练。
- 手腕绝对位置随标注保存；LSTM 默认只用 126 维手形特征，可选拼接区域特征（见下文"工位区域"）。涉及工具、零件的步骤仍需另行补充物体检测。

## 按时间表标注（推荐）

不必逐帧按键：填一张时间表，写明每一步的起止时间，脚本对视频跑 MediaPipe，生成与 `1_data_collector.py` 完全相同格式的 `annotation_*.csv`。

时间表 CSV（UTF-8，可用 Excel 另存为 CSV）：

```csv
source_video,cycle,step_label,step_name,start_s,end_s
D:\sop_vibe\videos\input3.mp4,1,1,,10.0,12.5
D:\sop_vibe\videos\input3.mp4,1,,操作,12.5,18
D:\sop_vibe\videos\input3.mp4,2,1,,0:31,0:33.2
```

上表只演示格式，不是实际步骤定义。

- `step_label` 与 `step_name` 填其一即可；用名称时从 `config/sop.json` 的 `labels` 查标签，两者都填则必须一致。
- 时间可写秒数（`12.5`）或 `分:秒`（`0:12.5`）。每段按左闭右开 `[start, end)` 换算成帧。
- 同一视频的时间段不能重叠；`cycle` 记录属于第几轮，仅用于核对。
- **没写进时间表的帧不会写入 CSV**，训练时自然切断序列，不会被当成空闲。需要训练"空闲"类，就把空闲时间段也写进表（标签 0）。
- 相对视频路径以时间表所在目录为准，或用 `--video-dir` 指定。

```powershell
# 先只检查时间表和视频（不跑 MediaPipe）
.\.venv\Scripts\python.exe timetable_annotator.py --timetable my_timetable.csv --dry-run
# 正式生成，默认写到 data\annotation_timetable_<视频名>_<时间>.csv
.\.venv\Scripts\python.exe timetable_annotator.py --timetable my_timetable.csv
```

## 工位区域与规则式识别（不需要训练模型）

很多步骤的区别是手进了哪个区域，而不是手形。区域定义在 `config/regions.json`（目前为空、未确认，等你提供），合成示例见 `examples/demo_regions.json`。

```json
{
  "confirmed": true,
  "regions": [
    {"id": "bin", "name": "料盒", "polygon": [[0.05, 0.55], [0.30, 0.55], [0.30, 0.95], [0.05, 0.95]]}
  ],
  "rules": [
    {"label": 1, "hand": "right", "region": "bin", "min_dwell_s": 0.3}
  ],
  "overlap_policy": "unknown",
  "max_dropout_s": null
}
```

- 坐标是相对画面宽高的 0–1 值（左上角为 0,0）。`id` 用英文（画在图上），`name` 可写中文。
- 规则：`hand` 取 `left`/`right`/`any`/`both`；该手腕在区域内连续停留 ≥ `min_dwell_s` 秒即判为该步骤。
- **左右手是 MediaPipe 的标签**。MediaPipe 假定画面是自拍镜像，未镜像的普通摄像头视频中它的 left/right 往往和工人实际的手相反。写规则前先用下面的预览加 `--hands` 核对。
- 证据不足时一律"无法确认"：手没检测到不算"不在区域"；停留因丢手被截断而不够长时记为 unknown；两条规则同时成立默认 unknown（`overlap_policy: "rule_order"` 改为取靠前的规则）；`max_dropout_s` 设定后才把短暂丢手按前后相同区域补齐。

先出图核对区域（带 0.1 间隔坐标网格，方便读坐标；未确认的区域也能画）：

```powershell
.\.venv\Scripts\python.exe roi_preview.py --video D:\sop_vibe\videos\input3.mp4 --time 10 --hands
```

规则识别：输出 `events.csv`（与模型推理的事件表格式相同，状态为 `rule`）、`region_dwell.csv`（左右手在各区域的每次停留）、`hand_tracks.csv`（逐帧手腕位置，可复用）；给出单轮起止时间则同时输出 SOP 报告。

```powershell
.\.venv\Scripts\python.exe rule_recognizer.py --video D:\path\video.mp4 --start 10 --end 30 --output outputs\rules_run1
# 改了规则后复用轨迹，不必重跑 MediaPipe；也可直接用 annotation_*.csv 与人工标注对照
.\.venv\Scripts\python.exe rule_recognizer.py --tracks outputs\rules_run1\hand_tracks.csv --output outputs\rules_run2
```

区域也可作为 LSTM 的附加输入：`2_train_model.py --regions config/regions.json`。每只手追加"是否检测到、手腕绝对 x/y、在各区域内与否"，特征版本变为 `…+wrist_region_v1`，区域定义随模型保存，推理时直接使用模型里的区域。特征版本或输入维度不符的旧模型会明确报错，需重新训练。

## 训练与离线推理

训练至少需要两个不同视频，训练和验证视频都应覆盖已确认的背景和动作标签；建议多次独立操作、不同人员/批次的视频。同一视频切出的文件不能当作独立验证视频。周期边界和动作含义确认前，不训练实际 SOP 模型。

```powershell
.\.venv\Scripts\python.exe 2_train_model.py --validation-video D:\path\validation.mp4 --epochs 50
.\.venv\Scripts\python.exe 3_inference.py --video D:\path\video.mp4 --start 10 --end 30 --output outputs/my_run
```

训练以视频为单位隔离数据，不随机拆分重叠窗口。连续原始帧先校验，再统一采样为 30 FPS；跳帧、标签变化、无手都切断窗口。模型保存类别映射、采样率和特征版本，推理按相同约定处理，不默认镜像。

离线推理先输出逐帧状态、动作片段和逐帧手腕轨迹（`hand_tracks.csv`）；只有配置已确认且明确提供单轮起止秒数，才生成单轮 SOP 报告。连续多轮见下一节。暂不支持摄像头实时输入。

## 连续视频切分多轮

`cycle_report.py` 读取 `3_inference.py` 或 `rule_recognizer.py` 输出的 `events.csv`，切出多轮后逐轮调用同一套规则检查，输出 `summary.md/json`、`cycles.csv` 和每轮的 `cycle_NNN/report.md`。

自动切分：在 SOP 配置的 `cycle` 中写开始/结束触发条件（`mode` 设为 `"auto"`）：

```json
"cycle": {"mode": "auto",
          "start_trigger": {"type": "step_start", "label": 1},
          "end_trigger": {"type": "step_end", "label": 3}}
```

- 触发类型：`step_start` / `step_end`（某步骤的可信片段开始/结束），`region_enter` / `region_exit`（`hand` + `region`，可加 `min_dwell_s` 过滤一闪而过）。区域触发需要 `--tracks hand_tracks.csv`。
- `end_trigger` 为 `null` 时，一轮到下一次开始触发为止；最后一轮没有结束依据，记为需复核。
- 开始后、下一次开始前没有出现结束触发：该轮记为"需复核"，不会判符合或异常。
- 区域进入/离开必须实际观察到"区域外"：视频开头手已在区域内不算进入；中途丢手不会制造新的进入。
- 不属于任何一轮的时段若识别到步骤，汇总中会提示"可能漏切了一轮"；没有对应开始的结束触发也会列出。

```powershell
# 合成示例（不是实际识别结果）：3 轮，分别为符合、缺步、证据不足，另有一段未归入任何一轮的步骤
.\.venv\Scripts\python.exe cycle_report.py --events examples/demo_multicycle_events.csv --config examples/demo_sop.json --auto --output outputs/demo_cycles
# 手动给出多轮起止时间（CSV 列：cycle, start_s, end_s）
.\.venv\Scripts\python.exe cycle_report.py --events outputsun1\events.csv --cycles my_cycles.csv
# 区域触发
.\.venv\Scripts\python.exe cycle_report.py --events outputsules_run1\events.csv --tracks outputsules_run1\hand_tracks.csv --auto
```

单轮 `--start/--end` 的用法保持不变。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

原始代码备份在 `backups/before_sop_foundation_20261009`。RTMPose 代码、旧 CSV 和旧输出视频未被改写。早期试验脚本在 `legacy/`，旧输出视频在 `outputs/legacy_videos/`。
