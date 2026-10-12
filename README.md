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
- 手腕位置现在保存为辅助数据；当前 LSTM 仍只使用原来的 126 维手形特征。涉及工具、对象或区域的 SOP 需另行补充输入。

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

## 训练与离线推理

训练至少需要两个不同视频，训练和验证视频都应覆盖已确认的背景和动作标签；建议多次独立操作、不同人员/批次的视频。同一视频切出的文件不能当作独立验证视频。周期边界和动作含义确认前，不训练实际 SOP 模型。

```powershell
.\.venv\Scripts\python.exe 2_train_model.py --validation-video D:\path\validation.mp4 --epochs 50
.\.venv\Scripts\python.exe 3_inference.py --video D:\path\video.mp4 --start 10 --end 30 --output outputs/my_run
```

训练以视频为单位隔离数据，不随机拆分重叠窗口。连续原始帧先校验，再统一采样为 30 FPS；跳帧、标签变化、无手都切断窗口。模型保存类别映射、采样率和特征版本，推理按相同约定处理，不默认镜像。

离线推理先输出逐帧状态及动作片段；只有配置已确认且明确提供单轮起止秒数，才生成 SOP 报告。第一版暂不支持摄像头和多轮自动切分。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

原始代码备份在 `backups/before_sop_foundation_20261009`。RTMPose 代码、旧 CSV 和旧输出视频未被改写。早期试验脚本在 `legacy/`，旧输出视频在 `outputs/legacy_videos/`。
