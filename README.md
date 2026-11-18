# 手部动作与最小 SOP 分析

油箱组件装配的工序规则已整理到 [SOP油箱组件装配.md](SOP油箱组件装配.md) 和 `config/sop.json`。程序已支持允许换序、按物理位置核对、重做和全部必做项完成判定。实际视频的识别证据仍需补齐；合成示例不代表实际识别效果。

## 可复用SOP平台 Demo

`prototype_sop` 是独立的交互原型，验证“动作原子 → 原子实例 → 工序卡片 → 工艺版本 → 工位绑定 → 执行记录”的顶层设计。油箱与端盖两套配置复用同一动作库和规则引擎；支持拖拽、组合、前置关系、参数与配置导入导出。现有LSTM候选和本轮人工复核通过适配器读取原资料，候选不直接成为完成证据，原有SOP和模型未被替换。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-platform.txt
.\.venv\Scripts\python.exe prototype_sop/server.py
```

打开本地 `http://127.0.0.1:8767/`。设计依据、原子性与复用限制见 [prototype_sop/NOTES.md](prototype_sop/NOTES.md)。工序编排与“对象与工位”页的修改可保存为草稿、校验通过后发布为新版本；“运行与回放”页的运行、证据、人工确认和判定落盘在 `platform_data/`（不入库）。端盖仅用于工艺配置复用演示，未接入该场景的视觉模型。

### 统一判定内核（2026-10-16）

`sop_kernel.py` 是唯一的规则判定实现：`sop_analysis.py`、`cycle_report.py`、`paint_step6_review.py` 和原型页面都调用它。工艺（`prototype_sop/recipes`）、工位绑定（`prototype_sop/bindings`）、原子库（`config/atoms`）与标签适配（`config/adapters`）分开管理；模型标签只出现在适配配置里。

本次有意改变的判定语义：

- 同一视频的证据允许重叠（双手并行、多来源）。同一动作同一目标的重叠证据合并为一次发生；来源对完成或数量的结论冲突时转复核。
- 数量为单次观察明确完成的累计数，多个片段或多个来源不相加。
- 未满足前置的早期操作，若之后在同一位置有效重做，记为返工、不判异常（用户确认）；没有重做仍为顺序异常。
- 前置步骤可能发生在未观测时段（间隙、轮次窗口从中途开始）时，记为证据不足而非顺序异常。
- 未观测与缺失分开：有阻断性间隙时，未出现的步骤显示为“无法观测”。
- 可选 `max_tolerated_gap_s`（秒）：不超过该值、且其中没有任何步骤候选的连续未观测时段不阻止判定，但仍列入报告。未配置时保持原行为，任何间隙都需复核；该数值需要业务确认后填写。
- `requirements_complete` 结束触发在全部必做项都有明确完成证据时即结束本轮，不再要求整轮 PASS；违规轮能闭合并判异常，间隙仍使该轮需复核。

用户已明确目标为节点连线式流程编排。当前demo的卡片拖拽仅调整布局，尚未实现流程画布；正式图语义及视频行为检测后台组成见 [SOP后台调研与设计](docs/research/SOP行为检测后台调研_20261014.md)。

部署后新增工位／工序／目标／原子的导入流程、能力缺口检查、反馈采样、独立验证及组合版本发布见 [新增场景与数据飞轮设计](docs/research/SOP平台新增场景与数据飞轮_20261014.md)。这些是待实现的平台职责，现有demo尚未包含完整训练与发布闭环。

## 油箱工序与视频初核

- 本地核对报告：`outputs/oil_tank_review/review.md`，对应视频的 02:30–05:45。
- `review_timeline.csv` 是候选操作区间，不是训练标签；`review_events.csv` 只标注已查看的明确动作帧，其余为 unknown。
- 原视频随机跳转定位不稳定；`video_review.py` 和区域预览已改为顺序读取解码时间戳。
- 位置草案在 `config/oil_tank_regions_draft.json`，仅适用于其参考画面；机位和油箱姿态变化，尚未启用区域识别规则。

```powershell
.\.venv\Scripts\python.exe video_review.py --video examples\input\40工位油箱组件.mp4 --start 150 --end 345 --interval 2 --output outputs\review_new
.\.venv\Scripts\python.exe sop_analysis.py --events outputs\oil_tank_review\review_events.csv --config config\sop.json --video D:\hands_detection\examples\input\40工位油箱组件.mp4 --start 150 --end 345 --output outputs\oil_tank_check_new
```

`order_mode` 默认 `strict`，保留固定顺序检查；油箱使用 `dependencies`，仅核对明确的前置关系。`prerequisites` 的 `scope: same_target` 要求同一物理位置的前置操作，`scope: all` 要求整个前置步骤完成。

油箱事件表额外使用三个可选字段：`target_id`（如 coupling_A、coupling_B、indicator）、`completed`（true/false，留空表示未确认）、`completed_units`（明确观察到的累计完成数量）。两个单圈片段不会自行相加成两圈，重复一个位置也不会补齐另一个位置。业务工步0对应模型标签1，模型标签0仍是背景。

用户补充后，原工步1、2a已合并为接头组件安装（标签2），完成要求接头及堵头均到位，预装堵头无需独立现场动作；螺母仍单独检查。清洁流程新增标签13“倾倒酒精至百洁布”，必须先于标签8布清洁。旧标签3已停用，旧标注需要复核后再用于训练。

2026-10-14补充工步6：本轮首次标记前，油漆笔至少蘸入红色油漆罐一次（新增动作标签14），然后覆盖两个接头和一个油位指示器的不同位置；无每处重新蘸漆的强制要求。流程配置已更新，实际动作识别尚未实现。两种工具的8张待标注原图在 `图像标注_紧固标识/图片`，同名VOC XML导出到 `图像标注_紧固标识/标注`。这批仅补充两种工具，应合并已有类别标注后再训练，334秒图片继续单独留作诊断；当前13类物体检测模型尚未包含这两种新工具。

上述工具标注已接收8组、15框，记录在 `data/object_paint_seed_v1/report.md`。用户说明Makesense没有遮挡字段：324/338/344秒的罐无遮挡，7个笔框均记录手部遮挡；其他罐框由助手逐图补充遮挡状态，原XML未改动。已合并为 `data/object_fullframe_v3`：15类、32张训练候选、311框，186/248/334秒三张诊断图继续隔离；334未标笔，诊断范围暂排除笔。该版本已完成80轮训练，当前15类候选模型为 `outputs/detector_paint_20261014_01/fit/weights/last.pt`，上一版13类模型继续保留。物体编号13/14对应罐/笔，独立于动作编号13/14的倒酒精/蘸漆。

本轮结果见 `outputs/detector_paint_summary_20261014/report.md`：训练外同录像的罐匹配9/9、笔5/7；原13类固定画面匹配仍22/28。保留NMS 0.5，追加可信整笔框优先的嵌套局部框处理，移除328/332秒两处笔局部重复框；通用NMS 0.3误删整笔框，未采用。当前 `detect_object_review.py` 默认使用15类模型及此处理；13类旧模型不启用笔处理。最终98张检测预览在 `outputs/oil_tank_paint_detection_20261014_03/report.md`。数据和规则仍用于同录像调试，尚未实现至少蘸漆一次或三处标记完成的自动判断。

### 工步6连续动作依据与首版试训（2026-10-14，当前进展）

用户确认324／334／344秒依次为接头A、油位指示器、接头B。310～355秒顺序抽取了451张画面，人工核对形成3段蘸漆和3处标记的包络与核心标签，见 [人工依据报告](outputs/paint_action_review_20261014_01/reference/report.md)。最后一处离笔包络到345.3秒；原先约345秒的截取会裁掉尾部。该人工依据只核对本轮蘸漆和标记位置，没有确认此前紧固或整个周期通过。

已完成首版工步6的手部与物体LSTM试训（50轮、连续15帧、10帧/秒、168维），分类为准备、蘸漆、接头标记、指示器标记，模型在 `outputs/paint_temporal_trial_20261014_01/paint_action_lstm.pt`。原手部模型保留；此模型的特征约定不同，不传给原126维推理入口。未标动作帧留空，额外准备标签仅来自310.1～312.8秒；没有以视频秒数为特征，没有随机拆分重叠窗口伪造验证集。

本次仅为同录像原型调试：166个训练窗口均匹配，但连续回看236个已标核心帧只有200帧同类；动作起点晚约0.8～1.1秒，指示器候选终点晚约2.9秒。训练后查看5张收尾诊断原图，4张误报标记或蘸漆，即使置信度很高。不能把训练窗口匹配当作实际准确率。详见 [连续回看对照](outputs/paint_temporal_trial_20261014_01/replay_review/report.md) 和 [训练记录](outputs/paint_temporal_trial_20261014_01/report.md)。

334秒等画面对物体检测训练仍保持隔离，但同时间段已经用于动作原型训练，因此不能充当整个识别系统的独立验证。模型重新加载、451张证据图和原视频指纹均已核对，156项程序检查通过，记录在 `outputs/paint_temporal_trial_20261014_01/verification.json`。

所有动作候选的目标身份、完成状态和次数保持空值；尚未自动区分接头A/B或证明笔头接触。局部放大7张画面未恢复短笔检测，记录在 `outputs/paint_tip_roi_trial_20261014_01/diagnostic.json`。下一阶段补充非标记动作和短笔／笔头样本，建立持续身份与接触证据，再用另一轮录像检查。普通SOP训练入口的独立视频要求继续适用，本次独立保存的原型没有替代该流程。

用户VOC图片标注可用 `import_object_annotations.py --source 图像标注 --output data\object_seed_next` 验证并整理，输出目录需为空。最新报告见 `data/object_seed_v3/report.md`：3组图片、27个有效框、13种类别，含酒精瓶。用户已修正第三组并确认首框类别为油位指示器，目前无待确认框。v1、v2保留为历史记录。这是后续扩标的种子资料，尚无独立验证或测试样本；首轮试训见下节。

## 识别评测与泄漏检查（2026-10-16）

`evaluate_recognition.py` 对照人工真值事件表评测模型／规则输出：事件级按同一动作、时间交并比一一匹配，给出漏检、误报、起止误差、位置正确／缺失／错误和未知率；给出轮次表时再做整轮对照（误放行、误告警、需复核）。被评测视频按内容指纹与训练谱系（数据集清单、标注CSV、试训摘要、人工依据）比对，出现过的视频只能以“开发诊断”出报告，`--role acceptance` 会被拒绝。同一视频复制到不同路径也能识别。

```powershell
.\.venv\Scripts\python.exe evaluate_recognition.py --truth 真值.csv --predictions 预测.csv --video 原视频.mp4 --adapter config\adapters\paint_step6_lstm.v1.json --cycles 轮次.csv --role acceptance --output outputs\eval_new
```

当前录像上的开发诊断（`outputs/eval_step6_lstm_20261016/report.md`，工步6 LSTM候选对照人工依据）：6个真值动作全部有时间匹配，但模型输出16段，10段为碎片或误报；起点平均晚约1秒，标记终点最多晚2.9秒；所有标记均无位置。该视频参与了训练，这不是准确率。新录像到位后用同一命令以 `acceptance` 角色评测。

## 工步6规则式候选证据（2026-10-16）

2026-10-19起这些规则已并入工艺识别配置，由 `recognition_engine.py` 执行，`step6_atoms.py` 已删除（见下文“识别配置并入工艺”）。以下为当时的规则与诊断记录。原 `step6_atoms.py` 由逐帧物体检测（`detections.jsonl`）生成蘸漆与标记的候选事件，规则在 `config/step6_atom_rules.v1.json`：

- 蘸漆（用户确认）：笔框伸进罐框上半部（罐口）。不设停留秒数，要求看到一次完整过程：先在区域外，再连续进入，再连续离开。“连续”按时间连续的帧计（`debounceFrames`，只去单帧抖动）；检测丢失的帧不进入也不离开，并打断去抖计数。可选 `minOverlapOfCan` 附加重叠比例，默认不启用。
- 接头身份（用户选择先试）：两个接头与油位指示器同帧可见时，靠近指示器的为A，另一个为B；否则身份未知。零件几何关系待新录像核实。
- 标记：按笔框与接头／指示器框重叠生成框架事件，不声明完成（用户决定先做框架）。
- 指示器标记改由人工确认（用户2026-10-16决定）：标记时持笔手与笔头被操作员头部和帽子遮挡，画面里没有接触证据。`config/sop.json` 标签12与v2工艺 `mark-indicator` 均设 `evidence_sources／evidenceSources: ["manual"]`，规则或模型结果只作提示，内核不据此判完成。
- 所有输出状态为 `candidate`，判定内核不把它作为完成证据；评测时用 `evaluate_recognition.py --include-candidates`。

手部事实层（`hand_facts.py`，各工步共用，不依赖mediapipe导入）：`extract_hand_landmarks.py` 在检测样本时间点保存MediaPipe双手21点；握笔手按握笔点（拇指尖与食指尖中点）到笔框的距离确定，不用MediaPipe左右标签（未镜像视频中左右相反）。原 `step6_atoms.py --hands` 只在 facts.jsonl 中输出握笔手，未参与判定，已随脚本删除；现在手部事实通过识别原语 `held`／`notHeld` 参与各工步的判断（用户要求融合进其他工步）。

### 油漆笔笔头关键点（待标注）

笔框无法区分“笔头没入罐口”（蘸漆）与“笔头搭在罐口边沿”（332秒误报）。新增YOLO11n-pose笔头／笔尾两点模型方案，由现有yolo11n检测权重迁移初始化，不需下载：

- `prepare_pen_keypoint_annotation.py` 已挑出68张画面到 `图像标注_笔头关键点/图片`，标注说明见同目录 `说明.md`（Makesense点标注：pen_tip / pen_tip_hidden / pen_tail / pen_tail_hidden）。
- `build_pen_keypoint_dataset.py` 校验点标注与图片指纹，生成YOLO-pose数据集；没有点的图片必须用 `--unlabeled negative`（无笔）或 `exclude`（无法判断，排除）说明，`--val-from` 按时间段留出验证；笔头被遮挡作为类别1（ultralytics关键点标志只区分标与未标，不能表达遮挡）。
- `train_pen_keypoints.py train／predict` 训练与逐帧预测；识别原语 `inRegion` 的 `hiddenTip` 判“笔头被遮挡且位于罐口内”，`contact` 的 `point: tip` 判“笔头落在目标框上”。工艺v4的蘸漆按笔头点识别、标记按笔框，均为候选等级，新录像验收前不升级。
- 这批画面来自已训练检测器的同一录像，训练出的模型只能做开发诊断。
- 第1版（2026-10-16，用户标注64张）：留出338秒后11张，类别9/11、笔头被遮挡4张找到2张、无可见误判为遮挡，笔头误差中位数33像素；工步6改用笔头判据后332秒误报消失，但蘸漆漏检严重。起初怀疑313.0～318.4秒及340.0秒共11张笔头／笔尾标反；用户确认313.0～318.4秒是工人用笔尾戳油漆罐（标注正确），只有340.0秒误标。修正版标注另存为 `labels_corrected_20261016.csv`，原导出不动，记录见同目录 `修正说明.md`。
- 人工依据修订（`data/step6_reference_v2`，用户2026-10-16确认）：笔尾戳罐不算蘸漆、也不识别，第一次蘸漆从313.0改为319.7秒（逐帧核对毛笔头到达罐口）。原依据保留；演示页和回看视频默认使用修订版。按修订版重评：笔框规则3次蘸漆全中但起点最多早6.7秒（把戳罐算进蘸漆）并有1次误报；第1版笔头模型中2次、起点误差≤1.7秒。`review_pen_keypoints.py` 用于对照标注检查关键点预测。

- 第2版（修正标注）：留出模型在338秒后的结果与第1版相同（训练集未变）；新增罐沿余量 `rimMarginRatio=0.05`（被遮挡笔头点标在入罐处即罐沿，320.1～320.2秒笔头点高出罐框上沿2～5像素，开发调参）。按修订版真值：全量模型（训练回看）3次蘸漆全中、0误报、起点误差≤0.4秒、终点≤0.7秒，戳罐与332秒罐沿均未误判；留出模型训练段2次全中、0误报，未见过的第3次漏检，泛化需更多样本。标记用笔头点判接触仍为0/3（保持框架）。回看视频 `outputs/sop_review_step6_tip_20261016`。

当前录像的开发诊断（`outputs/eval_step6_atoms_20261016/report.md`，检测器训练用过此区间，不是准确率）：3次蘸漆全部识别，起点误差≤0.2秒、终点≤1.1秒，另有1次误报（332.1～332.9秒标记指示器期间笔框经过罐口）；标记只匹配1/3，指示器标记期间多数帧检测不到笔，接头B身份按规则解析正确。

```powershell
.\.venv\Scripts\python.exe recognition_engine.py --facts outputs\facts_full_cycle_20261016 --start 310 --end 355 --output outputs\step6_new\observations.jsonl
```

## 工步识别演示视频（2026-10-16）

`render_demo_video.py --spec config/demo_full_cycle.json` 生成整轮演示：左侧视频顶部显示当前识别的工步及证据等级，只框当前工步相关物体；右侧列出13个工步节点，识别到后附关键帧与时间，未检测到、未识别（两圈检查，待复核）、需人工确认（指示器标记）均如实显示。工步6单独版本用 `config/demo_step6.json`。

数据来源：`extract_video_facts.py` 一次顺序读帧提取每秒10帧的检测、MediaPipe手部与笔头关键点；当时由 `step_rules.py`（`config/step_rules_oil_tank.v1.json`）按“手里拿着什么”给其他工步候选（2026-10-19起并入工艺识别配置）；工步6蘸漆用笔头关键点v2。全部来自同一录像的训练回看与规则候选，不是验收结果。

与整轮人工候选时间表粗对照（开发诊断）：螺母、清洁O型圈、安装O型圈命中且误报少；安装指示器、倒酒精、气枪命中但有误报；紧固指示器误报多（16段中13段不在对应区间）；紧固接头、安装接头组件未识别。

## 扳头检测与紧固规则v2（2026-10-17）

一把扭力扳手配两个可换扳头：接头／螺母用（`wrench_head_coupling`）与油位指示器用（`wrench_head_indicator`），用户决定用框。用户标注77张（另13张两种扳头均不可见作为背景），`build_wrench_head_dataset.py` 建数据集，`train_box_detector.py` 单独训练两类扳头检测器（原15类检测器不动）。同录像时间段留出（249～256、305～312秒，19张）：接头扳头 P0.97/R0.92/mAP50 0.98，指示器扳头 P0.90/R0.89/mAP50 0.86，非独立验证。

`config/step_rules_oil_tank.v2.json`：紧固由扳头框判断接触，扳头类型决定紧固哪类目标；被拧接头常被遮挡，故扳头碰到油箱也算接触。诊断发现15类检测器的“指示器工装”框与指示器扳头框重合（可能是同一物体，待用户确认），v2不再以工装为目标。整轮对照：紧固指示器由16段（13段误报）降为3段（2段短误报）；紧固接头由0/2次升为1/2次（7段中4段短误报）；222～230秒第一次紧固接头扳手被手臂遮挡，仍未识别。2026-10-19起该规则并入工艺v4的 `tighten-*` 识别配置，`step_rules.py` 已删除，配置文件只作历史记录。

## 演示接入平台判定内核（2026-10-17）

审核发现演示视频自己判断“已完成”，绕开了平台内核；同一批证据送进平台时，紧固接头／紧固指示器因适配器丢掉扳头区分而无法归属。现在：

- `evidence_adapter.py`：标签事件→内核证据的唯一转换，平台 `platform_api.reference` 与演示共用。适配器每个标签可声明 `targetRole`（工艺目标角色），事件没有具体位置时由工位绑定展开成“可能的物理目标”（`target_options`）。
- `sop_kernel`：可能目标只用于把证据归入正确的检查项，不能补齐具体位置覆盖（紧固接头只知是两处之一→待复核）；只有一个可能目标时直接确定位置。候选证据也记录归属（日志 `step`、`step_status.candidates`），但不计完成。
- `render_demo_video.py`：演示配置引用工艺 `recipe`、工位绑定 `binding`、适配器 `adapter`，节点按检查项ID（可加 `target`）定义，不再用整数标签；每个证据来源声明 `trusted`（开发演示对来源的选择）。节点状态全部来自内核，每有一条证据结束重新判定一次；渲染前核对视频指纹与工位绑定一致；输出目录另存 `judgment.json`（内核最终判定）。关键帧取该节点已结束证据中最长一段，中途有候选就有缩略图。（2026-10-19起演示不再读事件表和适配器，见下节。）

整轮演示（候选按不可信送入）结果：蘸漆由内核判完成；紧固指示器的3段候选正确归到“4b 紧固指示器”；指示器标记需人工确认；两圈检查无识别能力。若把全部候选按可信送入平台，紧固指示器、安装指示器、倒酒精、擦O型圈、气枪、蘸漆可判完成，紧固接头、螺母、接头标记因位置未定为待复核（候选规则尚不输出A/B身份的真实缺口），安装O型圈因前置证据不足待复核，指示器标记只认人工确认。

## 识别配置并入工艺（2026-10-19）

设计与取舍见 [docs/design/识别配置并入工艺_设计_20261019.md](docs/design/识别配置并入工艺_设计_20261019.md)，用户已确认。加一个工步只改工艺，换工位或模型只改工位绑定，识别实现只有一份：

- 工艺 `prototype_sop/recipes/oil-tank.json` v4（`sop.recipe.v3`）：检查项新增 `title` 与 `recognition`（逐帧条件、时序、目标规则、证据等级），只用 `objects` 中声明的逻辑对象；`recognitionGroups` 声明互斥组的冲突处理。
- 工位绑定 `prototype_sop/bindings/oil-tank-station40.json` v2（`sop.binding.v2`）：`models`（权重、指纹、画面信息文件）、`objects`（逻辑对象→检测类别，单个／多个）、`identity`（接头A/B：靠近指示器为A）、`recognitionDefaults`（握持阈值0.05、去抖2帧、时钟模型）。
- 识别原语 `recognition_primitives.py`（握持、未握持、接触、进入区域、身份、去抖成段），参数说明 `config/recognition/primitives.v1.json`；`recognition_engine.py` 校验配置并把画面信息转成内核观察，观察直接带检查项的动作、对象与目标，不经过整数标签和适配器（适配器只留给LSTM、人工复核表等外部来源）。
- 校验在配置时给出：未声明／未绑定的对象、类别不在模型类别表（`--check-models`）、参数越界、笔头点缺关键点模型、按接触解析目标却无身份规则、互斥组未声明或成员不可区分、检查项无法区分归属；并提示“只知是两处之一”的检查项（安装接头组件、安装螺母、紧固接头）结果将为待复核。
- 证据等级跟识别配置走：默认候选；标为已验收必须附与当前配置及模型指纹一致的验收记录，模型重训后自动失效。演示用运行上的 `developmentTrust` 临时信任，画面标“开发信任 · 未验收”。
- 等价验证：在 `outputs/facts_full_cycle_20261016` 上，新引擎与原 `step_rules.py`（v2）＋`step6_atoms.py`（蘸漆笔头点、标记笔框）的事件逐条一致（12个检查项、起止时间、目标、计数、完成状态），写成测试 `tests/test_recognition_engine.py`（本机有画面信息时运行）。两个旧脚本及其测试已删除，测试断言移植到 `tests/test_recognition_primitives.py`；原配置文件标注已被取代、保留作历史记录。
- 演示配置缩成工艺、绑定、画面信息目录与开发信任；节点、名称、要画的框（即识别用到的对象）都从工艺取。`render_sop_video.py` 改用同一原语与工位绑定。

## 运行服务与回放页（2026-10-20，第三步3a）

设计见 [docs/design/运行服务与回放页_设计_20261020.md](docs/design/运行服务与回放页_设计_20261020.md)，用户确认先做3a。平台服务 `prototype_sop/server.py`（FastAPI，依赖见 `requirements-platform.txt`）取代原 `serve.py`：

- 已发布配置按版本存放：`prototype_sop/recipes/<id>/v<n>.json`、`prototype_sop/bindings/<id>/v<n>.json`（`sop_configs.py` 读取）。油箱工艺 v4；工位绑定 v3 的来源改为“40工位相机”，模型条目登记推理参数、后处理与训练所用录像。
- 录像登记 `data/video_registry.json`（`video_registry.py`）：录像指纹、位置和所属相机来源。只有登记过、属于该工位绑定来源的录像能建运行；参与过模型训练的录像自动标“训练回看 · 仅开发诊断”，现有40工位录像即是。
- 一轮运行（`prototype_sop/run_pipeline.py`）：固定工艺与绑定完整快照 → 生成浏览器预览（原片为HEVC，转VP8 WebM，原片不动）→ 画面信息（按录像与模型指纹缓存；`extract_video_facts.py` 改为按绑定的模型清单提取，扳头模型不再单独跑）→ `recognition_engine` → `sop_kernel` 判定。后台单线程排队，失败可重试。现有 `outputs/facts_full_cycle_20261016` 已登记为缓存（`run_pipeline.py register-facts`）。
- 回放页（“运行与回放”）：浏览器播放预览并叠加当前工步用到的对象框与笔头点，节点状态随播放时间取内核的判定快照（`sop_run_view.timeline`，与演示视频共用同一份节点逻辑），关键帧取各节点已结束证据中最长一段；点节点看内核原因、全部证据并跳转；底部时间轴泳道。
- 人工确认：一条确认是一条可信的人工证据（已完成／确认未做），只追加，撤销另记一条；确认人自填姓名（暂无账号）。提交后只重新判定，几秒内刷新。
- 测试 `tests/test_platform_runs.py`：合成录像与合成画面信息走完整流程与全部接口（快照、缓存复用、失败记录、确认与撤销、视频分段请求），不需要模型。

## 识别配置表单、草稿与发布（2026-10-20，第三步3b）

- 工序编排页每个检查项下有“识别配置”表单：逐帧条件（手拿着／手没拿着／碰到／进入区域）可增删、调整顺序，对象从工艺对象中勾选，参数取值来自 `config/recognition/primitives.v1.json`；另有去抖、未知帧、目标规则、互斥组、是否报告完成与计数。证据等级只读，升级须走验收。
- “对象与工位绑定”页：编辑工艺对象与互斥组；工位绑定里逐个对象选检测模型、勾选类别（类别表从模型权重读取，`GET /api/models/<绑定>/<版本>/<模型>/classes`）、单个／多个、关键点模型；身份规则（如靠近指示器的接头为A）与默认参数。模型本身只读。
- 编辑时实时校验，错误与“只知是两处之一”等提示显示在对应检查项旁；有错误不能发布。
- 草稿保存在 `platform_data/drafts/`（不入库），刷新后自动载入；“放弃草稿”需再次点击确认。发布时工艺与工位绑定成对校验（只发布工艺时，须对该工艺的每个已发布工位绑定都通过），改动的一方写成只读的新版本文件（含发布人、时间、基于的版本），已有版本绝不覆盖；页面提示用 git 提交新文件。实现见 `prototype_sop/config_publish.py`、`prototype_sop/config_editor.mjs`。
- 试用发布而不改动仓库：`prototype_sop/server.py --port 8768 --configs <配置副本目录> --data <数据目录>`。本次浏览器实测即在 `platform_data/sandbox` 副本上完成（新增对象并映射类别、改紧固接头条件、成对发布 v5／v4、单独发布绑定、错误阻止发布、放弃草稿）。
- 校验补充：逐帧条件的对象列表不能为空。

## 流程画布（2026-10-21，第四步）

设计见 [docs/design/流程画布_设计_20261021.md](docs/design/流程画布_设计_20261021.md)，按推荐取舍实现：

- 工序编排页默认是流程画布（可切回列表）：节点＝检查项，分组框＝工序卡片，连线＝前置关系（实线“全部”、虚线“对应位置”），没有连线即可并行。从节点右侧拖到另一节点左侧新增前置；点连线可改关联方式或删除；成环、或“对应位置”不合法时拒绝并说明原因；从动作库拖入画布新增检查项；拖动节点到别的卡片框内即移入该卡片；自动排布让每张卡片占一条横带，框不重叠。点节点打开原有的检查项表单（含识别配置）。
- 布局单独存 `prototype_sop/layouts/<工艺id>.json`（`GET/PUT /api/layouts/<id>`），随“保存草稿”保存，不产生工艺新版本、不进入识别指纹；草稿栏区分“执行关系改动（需发布）”和“布局改动（保存即可）”。
- 回放页增加“流程图”视图（只读），节点颜色随播放时间取同一份内核快照，点节点打开证据与人工确认面板。
- 技术：React Flow（`@xyflow/react` 12.3.6，MIT）＋React 18.3.1，源码在 `prototype_sop/canvas/`，`npm run build` 用 esbuild 打包成 `prototype_sop/canvas.bundle.js`／`.css` 并入库；运行时不需要 Node 和网络。改画布源码后需在 `prototype_sop/canvas` 下 `npm install` 一次、再 `npm run build`。
- 图与 `requires` 的互转、连线规则、自动排布在纯函数模块 `canvas/src/graph_model.mjs`，`node --test` 测试；连线合法性用例 `canvas/test/connect_cases.json` 同时由 `tests/test_canvas_model.py` 交给判定内核核对，二者结论必须一致（该测试也会在装有 Node 时运行画布的 JS 测试）。
- 对照中发现并修正内核漏洞：“对应位置”前置若不覆盖本步骤任何目标（如把“蘸漆”设为“接头标记”的对应位置前置），内核判定时会悄悄忽略这条前置；现在 `validate_plan` 直接报错，画布也不允许这样连。

## 页面结构：新手入门与一屏布局（2026-10-22）

- 顶栏一行：当前工艺、四个主页面（开始／工序编排／对象与工位／运行与回放）、“更多”（规则试算、平台架构、导入导出）和“怎么用”。下面一行写本页做什么；编辑类页面在这一行右侧显示草稿状态与保存、放弃、发布按钮，发布在弹窗中填写发布人。
- “开始”页：三步上手（看懂工艺 → 运行一段录像 → 回放并确认），已发布版本、草稿、运行数量与最近一次结果，以及名词速查。“怎么用”抽屉按当前页面给出步骤、注意事项和名词。
- 宽度 ≥1100、高度 ≥560 的窗口里整页不滚动，各面板内部滚动（1280×600、1366×657、1920×940 实测）；更窄或更矮时恢复整页滚动。
- 工序编排：未选节点时右侧显示操作说明和图例，点节点才显示配置，“关闭”回到说明。
- 运行与回放：左侧运行记录（默认只看当前工艺），“＋ 新建运行”在弹窗里填写，默认选当前工艺的最新版本，并沿用同一录像上次的时间段。回放时视频按自身比例占满高度（参考录像是竖屏），右侧是工步卡片或流程图，下方是时间轴；点工步后，右侧换成该工步的证据与人工确认，“← 全部工步”返回。
- 提示改为底部浮条：普通消息 10 秒后消失，校验错误保留到修正或手动关闭。页面地址带 `#editor`、`#runs` 等，刷新后停在同一页。
- 服务对页面文件返回 `Cache-Control: no-cache`，更新后刷新即可，不会出现新页面配旧脚本。

## 回放页增强（2026-11-03）

借鉴明细见 [docs/research/借鉴复用明细_20261103.md](docs/research/借鉴复用明细_20261103.md) 第⑥组（H1、H3、H10、G10）。只改显示，结论全部来自内核的判定结果：

- 结论原因：运行标题下一行摘要（如“10 个工步未完成 · 1 个工步待复核 · 有未覆盖时段”），展开后逐条列出未完成工步及原因（只有候选证据、只认人工确认、未配置识别、本轮未检测到、内核复核原因）、顺序异常、测量不符、步骤重复、返工和无证据时段，严重的在前。点一条打开对应工步并跳到它最早的证据。
- 播放条：上一个／下一个证据边界、播放暂停、当前时间、倍速（0.25～4×）。快捷键：空格／K、←→（0.1 秒）、Shift+←→（1 秒）、J／L（5 秒）、[ ]（证据边界）、-／+（调速）；输入框里打字时不响应。
- 播放经过顺序异常、待复核、目标未绑定或返工的证据起点时，视频底部弹出 4 秒提示（工步名＋内核说明）；拖动或跳转越过的不弹。
- 时间轴：最上面一行用灰斜纹标出没有任何证据的时段；异常证据加红框（顺序异常）、橙虚框（待复核）或蓝点框（返工）；点工步名打开该工步。
- 逻辑在 `prototype_sop/replay_model.mjs`（不依赖页面），测试 `node --test prototype_sop/test/*.test.mjs`。

## 工步时间段真值（2026-11-03，11-04 改为按完成时刻切分）

借鉴明细第③组（C1、C2、H3）。真值只用于评测识别，不进入本轮判定。用户确认（11-04）：基本不会同时做两个检查项，真值采用 EricPomerantz/SOP 的约定——**一条首尾相接、铺满时间段的时间线，每段从上一段完成算到本段完成**（取下一个零件也算在本步里），段的结束就是该步的完成时刻；没人操作标 `idle`（空闲），SOP 以外的操作标 `off_sop`（非SOP动作）。同一检查项再做一次是新的一段，不合并；有多个目标时标明目标。“看不清”表示确实完成了但画面看不到。

- 回放页时间轴切到“真值修正”：第一次打开时按本轮识别的完成时刻起草（所有归到检查项的证据，含候选和人工确认，同一检查项和目标相隔不到 0.3 秒的合为一次，以其结束为完成时刻；最后一次完成之后记为空闲）。这是 EricPomerantz/SOP 的 `cut`，但没有用“画面无人”自动切出空闲，需要人标。最上面两行是“空闲”“非SOP动作”，下面每个工步一行，各段画在自己的行上，右端粗线是完成时刻。
- 操作：点工步名后在播放位置按 I，让它从这里开始（上一段在此完成）；N、X 分别让空闲、非SOP动作从这里开始；点色条后可改工步、目标、开始（上一段的完成）、完成时刻，拖两端，标“看不清”，写备注，删除（时间并入前一段）；Ctrl+Z／Ctrl+Y 撤销重做；离开或切换运行前提示未保存的修改。编辑函数移植自 EricPomerantz/SOP `web/src/timelineEdit.ts`（`3f004fd`），文件头注明来源。
- 保存：填保存人，写成新版本 `data/truth/<录像指纹前16位>/<工艺>/v<n>.json`（`sop.truth.v2`；v1 是 11-03 的“动作起止”定义，没有保存过真实数据）。保存前检查从时间段开始到结束首尾相接、没有空档；须基于最新版本，避免两人互相覆盖；这一轮时间段以外的旧行原样保留（跨边界的行在边界处截开），`reviewed` 记录核对过的时间段。沙盒服务（`--data`）写到其数据目录下的 `truth/`。
- 对照：识别出的完成（同样合并后取结束）与真值同一检查项、目标相容的一段配对，完成时刻落在该段内或晚不超过 1 秒算命中，误差＝识别完成－真值完成。显示命中、召回、精确、完成时刻误差中位与最大；每个工步显示“命中/真值”，悬停看漏检、看不清、多出和误差。“看不清”的完成没被识别时单列，不算漏检；多出的识别会记下它落在哪一段（如空闲、非SOP动作）。训练用过的录像标“仅开发诊断”；真值与起草结果完全相同时提示“还未修正，对照没有意义”。
- 代码：`truth_timeline.py`（起草、校验、对照、版本存储，无视觉依赖，测试 `tests/test_truth_timeline.py`）、服务接口 `GET/POST /api/runs/<id>/truth`、页面编辑逻辑 `prototype_sop/truth_model.mjs`（测试 `prototype_sop/test/truth_model.test.mjs`）。
- 尚未做：用真值批量评测多段录像、顺序相似度等指标（第①组），用手部事实自动切出空闲，以及按真值推出状态标签。

## 配置体验：检查清单、自动保存与参数说明（2026-11-04）

借鉴明细第⑧组（G1、G6、H5）。用户先选这一组；第①组等有真实真值后再做，第②组需考虑油箱会转动（用户 11-04 确认）。

- 配置检查：草稿条最左边“配置检查：N 个错误 · N 项待补 · N 条说明”，点开是清单，点一条直接打开要改的地方（工序编排里的检查项并展开识别配置，或对象与工位的对应页签）；工序编排未选节点时右侧列出前几条，发布弹窗里列出待补项（不影响发布）。清单先放服务端校验的错误和提示（检查项编号换成工步名），再补服务端允许但会让识别失效的项：未配置识别（只认人工确认的不算）、目标角色在绑定里没有位置、对象已映射但没选类别；说明类有“按设计只认人工确认”、识别未验收的检查项（合成一条）、未被使用也未映射的对象。逻辑在 `prototype_sop/config_checks.mjs`（测试 `prototype_sop/test/config_checks.test.mjs`）。
- 自动保存：编辑停下 1.5 秒后自动存草稿（工艺、绑定、节点布局），草稿条显示“有改动，稍后自动保存／保存中／草稿已自动保存 时:分:秒／自动保存失败”；“保存草稿”改为“立即保存”。保存总是针对正在编辑的工艺：切换工艺前先存完当前工艺，失败时询问；关闭页面前有未保存改动会提示。“恢复已发布版本”现在等于放弃草稿，需确认。
- 参数说明：识别配置（判断用、目标未检测到时、区域、上沿放宽、去抖帧数、最多容忍未知帧、目标、互斥组、完成与计数）和工位绑定（工位上的数量、握持距离、默认去抖、采样时钟）旁边的“?”，悬停说明做什么、调大调小的影响。
- 未做：场景模板和工位树形导航（目前只有两个工艺、平台还没有“新建工艺”流程，等需要时再做）。

## 后台任务：训练与测速（2026-11-04）

借鉴明细第⑤组（E1、E2、E3、H6、G9），做法参照 EricPomerantz/SOP 的 `jobs`（`3f004fd`）：任务即文件夹，请求只能选固定的任务种类和参数，不能带命令。

- 入口：顶栏“更多 → 后台任务（训练、测速）”。新建任务选种类：**训练框检测模型**（`train_box_detector.py`，如扳头）、**训练关键点模型**（`train_pen_keypoints.py`）、**模型测速**（`benchmark_models.py`）。数据集只能选 `data/*/data.yaml`（按有无 `kpt_shape` 分框检测／关键点，并标明验证集是否就是训练集）；测速的模型只能选已发布工位绑定里的模型和 `outputs/*/fit/weights/last.pt`，录像只能选登记过的录像。轮数 1～300，输入尺寸 320～960。
- 执行：服务内一个后台线程按创建顺序逐个执行，每步是项目目录下的 `python -u <脚本> <参数>`，输出到 `outputs/jobs/<任务编号>/`（不入 git）。记录在 `platform_data/jobs/<编号>/`：`job.json`（状态、参数、步骤、输出）、`log.txt`、`progress.json`。排队中的任务直接取消；进行中的写取消标记，0.5 秒内结束整个进程树（Windows 用 `taskkill /T`）。服务重启时，进行中的任务记为失败（输出可能不完整）。与录像运行的队列相互独立，同时进行会互相拖慢。
- 进度：`job_progress.py` 在任务环境里（`SOP_JOB_PROGRESS`）写进度，命令行使用时什么都不做。训练脚本注册 Ultralytics 每轮回调，记录每轮的损失和验证指标；训练结束后 Ultralytics 对最终权重的那次验证单独记为“最终验证”，不算一轮。页面显示进度条、mAP 与损失曲线、测速结果（平均／P90 毫秒、帧/秒，本机 CPU，不含解码）、参数、输出路径和日志尾部（去掉进度条重绘和终端控制字符）。
- 测速：在录像开头 60 秒内均匀取帧（`--span` 可改），先预热 5 帧，再逐帧计 `model.predict` 的耗时；报告写明机器、CPU 核数和权重指纹。实测（2026-11-04，i5-12500）：扳头模型 640 输入平均 27 毫秒／帧（约 36 帧/秒）。
- 训练出的权重不会自动进入工位绑定；要用新模型，到“更多 → 模型”放进工位绑定草稿并发布（见下节）。同一录像的数据集上的指标只是开发诊断。
- 测试：`tests/test_jobs.py`（存储、参数校验、真实子进程的完成／失败／取消、接口、进度记录、测速统计）、`prototype_sop/test/jobs_model.test.mjs`。

## 模型登记、试跑与替换（2026-11-09）

借鉴明细第⑨组中的 G5（VIS 模型管理）与 H8 的“设为当前模型”；平台内标注（H7）未做，标注仍用 Makesense。

- 入口：顶栏“更多 → 模型（试跑、替换）”。左侧列出已发布工位绑定用到的权重和所有 `outputs/*/fit/weights/last.pt`（含 `outputs/jobs/` 下后台任务训练出的），在用的排在前面。不复制文件，只读训练留下的 `args.yaml`、`results.csv`、数据集的 `data.yaml` 与 `manifest.json`：数据集、轮数、输入尺寸、类别、关键点数、最好一轮的 mAP／精确率／召回率（关键点模型按姿态指标），以及验证集是训练集本身还是同录像的另一时间段。还列出被哪些工位绑定版本使用（按路径或 sha256 匹配）。
- 试跑：选登记过的录像、时刻、置信度阈值，可再选一个同类模型并排对比（没在用的模型默认与它会替换的那个对比）。服务读出该帧（从头顺序解码：这批 HEVC 录像用 OpenCV 跳转会落到错误的帧或失败，顺序解码约 4500 帧/秒，最多约 2 秒），各模型按训练时的输入尺寸推理，返回画面与 0～1 坐标的框和关键点，页面画出并列出两模型各类别数量的差别。新加载的模型先预热一次，耗时只计推理（实测笔头关键点约 25 毫秒）。只看一帧，不代表整段效果。
- 放进工位绑定草稿：只替换当前工艺工位绑定里已有的模型位置（不新增），并要求：类型相同；框检测模型须包含绑定对象在用的全部类别；关键点模型的类别须与原来一致且顺序相同（类别 1 表示笔头被遮挡）；须勾选训练画面来自哪些已登记录像（默认沿用被替换模型的记录），这些录像以后只能做训练回看。服务只返回新的模型位置内容（权重、sha256、训练录像、来源说明、`registered` 记录），由编辑页写入草稿并自动保存；发布仍走原来的校验和版本流程。因为验收指纹含模型 sha256，换模型后相关检查项自动退回未验收，配置检查里可见。
- 对象页的类别表改为按草稿里每个检测模型位置的权重读取（新增 `GET /api/models/classes?path=`），替换后映射下拉即是新模型的类别。
- 顺带修正：`benchmark_models.py` 在 `--start` 不为 0 时同样因跳转取错帧，改为从头顺序读取。
- 接口：`GET /api/models`、`POST /api/models/trial`、`POST /api/models/registration`、`GET /api/models/classes`。代码 `prototype_sop/model_registry.py`（cv2、ultralytics 只在试跑和读类别时导入）、`models_model.mjs`（纯函数）、`models_page.mjs`。测试：`tests/test_model_registry.py`、`prototype_sop/test/models_model.test.mjs`。

## 回归对比与录像用途（2026-11-09，优化项批次 0）

动内核或换模型之前的安全网：同一段录像分别用已发布版本和候选配置各跑一遍，逐项列出变了什么。做法参照 EricPomerantz/SOP 的 `evaluation/compare.py` 与 `recordings.py`（`3f004fd`）、VisionInspectionSystem 边缘移植的逐条件一致率对拍，以及 Ultralytics 指南中的“固定回归集”和“影子运行”。

- **录像用途（E2）**：`data/video_registry.json` 的每段录像有 `purpose`，取值为训练、调参、测试，改动记在 `purposeHistory`。现有参考录像标为“训练”（现有模型都用它训练过）。规则：
  - 登记时必须选用途；
  - 已出现在已发布绑定的训练来源或数据集记录中的录像，不能登记或改为“测试”（`POST /api/videos/<sha>/purpose`）；
  - 模型页替换模型时，测试录像不能勾为训练来源；
  - `evaluate_recognition.py --role acceptance` 要求录像登记为“测试”且不在任何训练谱系中，开发诊断报告注明登记用途。
- **固定回归集**：`data/regression_set.json`（在 git 里），每个用例写明录像、时间段、工艺和工位绑定。目前只有一个用例：参考录像 150–346 秒的一整轮，属于训练录像，所以只能做开发诊断。
- **影子运行**：草稿按“影子运行”走同一条流水线（复用画面信息缓存），运行记录带 `shadow` 标记，不能人工确认，在运行列表和回放页标为“影子运行 · 仅对比”。已发布版本的运行，设置相同时直接复用已有的。
- **对比内容**（`prototype_sop/run_compare.py`，纯函数，不需要真值）：
  - 整体结论；
  - 每个检查项的状态和首次完成时刻（相差 0.5 秒内算不变）；
  - 识别片段的一一对应（时间交并比 ≥ 0.3），以及只有一边有的片段；
  - 每帧识别条件：全部帧一致率、两边都能判断的帧的一致率（行为级），以及真→假、假→真、变为未知、变为可判断的帧数；
  - 问题清单的增减。

  两边都不计人工确认，只比较配置的差别。识别阶段现在把逐帧条件存为 `frame_states.json`；这之前的运行没有这个文件，就不做逐帧对比。
- **页面（P6）**：“更多 → 回归对比（发布前）”，编辑页顶栏有“回归对比”按钮。可以对比当前草稿（先保存未保存的改动），也可以对比任意两个已发布版本。只看有变化的行，可以打开两边的运行。运行失败时报告不缓存，在“运行与回放”里重试后对比会自动补齐。
- 接口：`GET /api/regression/set?recipe=`、`GET|POST /api/regressions`、`GET /api/regressions/<id>`、`GET /api/compare?a=&b=`。
- 实测（沙盒，2026-11-09）：把“4a 紧固接头”的允许连续未知帧从 10 改为 30。各检查项结论和 1960 帧的逐帧条件都不变，只有一段识别片段从 240.7–240.9 秒延长到 240.7–244.5 秒（原来被未知帧截断），与这项参数只影响片段切分相符。
- 测试：`tests/test_regression.py`（对比、影子运行、复用、失败后重试、用途规则）、`prototype_sop/test/compare_model.test.mjs`。

## 识别与判定改进（2026-11-09，优化项批次 1）

原则：新机制默认都不开启（或默认值就是原来的行为），已发布配置的判定不变。参考录像 150–346 秒的 36 个识别片段、原运行的结论、节点状态和 12 条问题均已核对一致。要不要在某个检查项上开启，先在草稿里改，用“回归对比”看清变化，再决定是否发布。

- **去抖与遮挡（R1、R2、R4）**：识别配置可选 `exitDebounceFrames`、`voteFrames`、`holdOccludedFrames`，三项都可在工位绑定 `recognitionDefaults` 里设默认值。
  - `exitDebounceFrames`：离开帧数，不填与进入帧数相同。
  - `voteFrames`：先在最近 N 帧里多数表决，再去抖；须为奇数。只用过去的帧，起止时刻会晚约半个窗口。
  - `holdOccludedFrames`：某帧判断不出，但有手正处在物体上次出现的位置时，视为被挡，沿用上次判断，最多保持这么多帧；什么都没看到时仍为未知。
  - 参考录像上全部检查项都打开时的影响：离开 5 帧会把断开的片段接起来（如紧固接头 3 段合为 248.7–252.4 秒）；投票 5 帧、被挡保持 10 帧都会多出片段（如“1、2a 安装接头”从 0 段变为 3 段）。没有真值，判断不了这些新片段对不对，所以没有在已发布配置里打开。
- **手部事实（F1、F2、F3）**：`hand_facts` 增加握紧程度 `finger_curl`（取自 MacTian/AI-SOP `backend/inference/gesture_classifier.py`，`50df67b`）和手形校验 `hand_pose_problem`（取自 VisionInspectionSystem `MediaPipeHandDetector.cs` 的 `ValidateHandPose`，`c3121fe`）。
  - “手拿着”可加 `minCurl`：手指弯到这个程度才算握住。
  - 新条件 `handMotion`：物体旁的手相对物体在动，可要求来回；物体跟着手一起转不算。
  - 工位默认值 `handPoseFilter`：丢弃不像手的检测。参考录像 2840 次手部检测中有 6 次被判为不像手，抽查都是真手（握拳、手背），没有人脸，所以默认不开。
- **状态变化（R3）**：新条件 `pickedUp`（现在拿着，且往回若干帧内看到它没被拿着）和 `putDown`（反过来），依据 Wang 等（IJAMT 2026）“有→无、无→有”的定义。各帧串成链，供回看前面的帧（`recognition_primitives.link`）。
- **判定输出（K5、K6）**：
  - 内核 `merge_repeats`：同一工步、同一位置、同一缺失前置的多次提前操作合为一条问题，带次数和时间范围，借鉴 EricPomerantz/SOP 的 `_Streak`。
  - 内核 `next_steps`：列出前置已完成、尚未完成的工步，以及可以做的位置。回放快照带上它，节点卡片标“可做”。
- **身份稳定性分析（R8）**：`identity_stability.py` 按检测框重叠把接头串成轨迹，统计“离指示器近的为 A”能定出身份的比例，以及同一零件身份翻转的次数，只出报告。
  - 参考录像：看到接头的 1474 帧中只有 157 帧（10.7%）能定身份，翻转 3 次，集中在 302–307 秒。
  - 报告在 `outputs/identity_stability_20261109/`，可作为组②（目标身份）的依据。
- **评测指标（E3）**：真值对照增加两个比例和一个计数，显示在回放页的真值摘要里。
  - 命中中需复核：识别命中了，但证据等级不是已验收；
  - 无识别配置：工步根本没有配置识别；
  - 误报数。
- **纠正原因（P7）**：人工确认时可以选原因，记在确认记录里，选项由服务给出（`run_pipeline.CAUSES`）。可选原因：
  - 识别没错，只是确认；
  - 模型认错或漏认；
  - 识别规则不合适；
  - 对象或位置对应错；
  - 画面问题；
  - 装配确实有问题。
- 编辑页：新条件和新参数都有表单和“?”说明。
- 测试：新增用例分布在 `tests/test_recognition_primitives.py`、`test_recognition_engine.py`、`test_hand_facts.py`、`test_sop_kernel.py`、`test_identity_stability.py`、`test_truth_timeline.py`、`test_platform_runs.py`。

## 工序编排上手：新增工步向导、新建动作、撤销（2026-11-10）

用户反馈：发现工艺漏了工步，但动作库不能在页面上扩充，加一步要懂“检查项、操作对象、目标角色、完成条件、前置关系”等一串概念，加完也看不出会变成什么样。本次按防呆和所见即所得做了以下改动。

- **新增工步向导**：入口是左上“＋ 新增工步”。点动作库里的动作、把动作拖进画布卡片或列表、“组合到此卡片”，都会打开同一个向导并预先填好，不再直接生成一个半配置的检查项。向导按顺序问 5 个问题：
  1. 做什么：选动作；新建动作也从这里进入。
  2. 对什么、在哪里：可选已有的位置组，也可以当场新建位置组和具体位置（同时写进工艺 roles 和工位绑定 roles、targetNames）。
  3. 怎样算完成：每个位置各做一次，或累计做够次数。
  4. 放在哪、在谁之后：新卡片插在选定卡片后面，或放进已有卡片；前置步骤默认勾选前一张卡片的步骤；可选“全部完成”或“同一位置完成即可”。
  5. 怎么判断做完：先只靠人工确认，或照搬已有工步的识别方式。照搬时去掉验收记录，只算候选。

  右侧实时预览：卡片放在第几张、里面有哪些步骤（新步骤高亮），以及判定时这一步要求什么的一句话。
- **防呆**：有红色问题时“添加到工艺”不可点。会拦下的情况：
  - 与已有工步动作、对象、位置完全相同：内核分不清证据属于哪一个，向导会指出是哪一步，并说明该怎么改；
  - 位置组重名，具体位置重复或为空；
  - “同一位置完成即可”但前置步骤做在不同位置；
  - 次数不是正整数；
  - 漏填名称、动作、对象。

  黄色提示：没选前置（顺序不会被检查）；只能人工确认；新位置组会改动工位绑定。逻辑都在 `prototype_sop/step_wizard.mjs`（纯函数，有测试）。
- **一句话说明**：在编辑页选中任一检查项，最上方用一句话写出按当前设置它要求什么，例如：“「安装指示器」完成后，用密封圈对 指示器O型圈槽 做「安装」；由画面识别（结果需复核，验收后才算数）”。
- **新建动作**：从动作库下方“库里没有？新建动作…”或向导第 1 步进入。
  - 填写名称、一句话说明、常用操作对象（可新建）、通常的完成方式和计数单位。
  - 输入名称时会提示库里相近的动作，点一下就直接用，避免重复。
  - 写入方式：通过 `POST /api/library/atoms` 追加到 `config/atoms/library.v1.json`，库版本号加 1，并记下添加人。新动作的编号是 `custom.aN`，新对象是 `custom_N`。
  - 已有动作在页面上不能修改或删除。动作库在 git 里，添加后要提交。
  - 沙盒（`--configs`）若有自己的 `atoms/library.v1.json` 就用它，试用不会改到项目的动作库。
  - 每次运行记下其工艺用到的动作定义（`run.atoms`），以后动作库再变，旧运行重判也不受影响。
- **撤销／重做**：编辑页和对象页的每次修改都能用 Ctrl+Z 撤销、Ctrl+Y（或 Ctrl+Shift+Z）重做，顶部也有按钮，最多保留 60 步。“恢复已发布版本”之后也能按 Ctrl+Z 找回草稿。切换工艺时清空撤销记录。节点在画布上的位置不在撤销范围内。
- 测试：`prototype_sop/test/step_wizard.test.mjs`（用已发布的油箱工艺和绑定），`tests/test_atom_library.py`。

## 逐帧标签与特征数据集（T2，2026-11-18）

为以后的逐帧工步模型（T1，MS-TCN）准备数据：把一次已完成运行的画面信息缓存，和这段录像保存的真值，转成每 0.1 秒一行的表。

```
.\.venv\Scripts\python.exe frame_dataset.py --run 20261118-153308-948b --output outputs/frame_dataset_20261118
```

- **标签列**：
  - `label`：所在真值段的工步；在复核范围内但不在任何段里的记 `none`（真值 v3 的约定：没标的时间就是没有完成任何工步）；在复核范围外的留空，训练时不计入。
  - 另有 `target`、`occluded`、`completion`（段结束那一帧为 1）、`reviewed`。
- **特征列**：
  - 每个物体：是否检出、框的中心、宽高（都按画面归一化）、置信度；
  - 最多两只手，从左到右：握持点、手腕、握紧程度；
  - 每个检查项本帧的条件真假（`state:<检查项>`，未知时留空）。
  - 没检出的物体和手，数值记 0、`present` 记 0。
- **输出**：每次运行一个目录，含 `frames.csv` 和 `meta.json`（版本、标签计数、列名）；另有总的 `manifest.json`，按录像用途划分：训练→train、调参→validation、测试→test。同一段录像出现在两个划分里会报错。
- **首次生成**：参考录像，真值 v2，共 1960 帧、117 列、18 个完成时刻。这段录像的用途是训练，所以只能放进 train，评测还要等新录像。
- 测试：`tests/test_frame_dataset.py`。

## 真值对照的整体指标（E4，2026-11-18）

真值对照的合计里新增三项，回放页“真值修正”状态行也会显示（鼠标停留看说明）：
- **系统级 F1**：所有工步合计，2×命中÷（真值段数＋识别次数）。
- **顺序相似度**：真值的完成顺序和识别的完成顺序有多像，等于 1−编辑距离÷较长序列的长度。同一工步连着报几次只算一次；多报、漏报、顺序颠倒都会扣分。
- **平均延迟**：命中的识别完成时刻比真值平均晚多少秒，负数表示提前。

参考录像、真值 v2 上：
| | 系统级 F1 | 顺序相似度 | 平均延迟 |
|---|---|---|---|
| v6 | 31% | 26% | 提前 1.7 秒 |
| 时序调优草稿 | 43% | 29% | 提前 1.3 秒 |

顺序相似度低，主要是“环绕检查”多报了很多次。

## 流程画布改造：从左往右排布、节点与外观（2026-11-10）

用户反馈画布质感差。评估结论是先改造，不换画布库：问题出在我们的排布、连线和节点设计上，React Flow 本身都支持（评估见对话记录）。本次做了两部分。

- **排布与连线**（`canvas/src/graph_model.mjs` 的 `autoLayout`）：
  - 改为从左往右排。卡片按跨卡片的先后关系分列，一张卡片总在它要等的卡片右边。
  - 和其他卡片没有先后关系的卡片，跟在卡片顺序里前一张卡片所在的列。
  - 同一列的卡片向下堆叠：第一列按卡片顺序；后面各列对齐到各自的前置步骤，无关卡片排在最后。
  - 卡片只向右让开它的前置卡片和左右相邻的卡片，一张很宽的卡片不会把后面所有列都推远。
  - 卡片内部同样按先后分列，同列步骤上下居中。
  - 油箱工艺从约 2500 高的单列，变成约 1190×1040；所有连线都从左指向右，卡片框互不重叠（有测试）。
  - 连线改为圆角直角线，并带箭头。“全部完成在前”是默认关系，不再挂标签；只有“对应位置”保留标签和橙色虚线。可由其他连线推出的连线标“可省”。点选连线后出现“全部／对应位置／删除”。
  - 卡片框改为浅色底，并带标题条（编号徽标 + 名称）。
  - 打开时整条流程装得下就全部显示，否则从左上角（最先的步骤）以可读的缩放显示。
  - 已保存的节点位置照常使用（连线方向本来就是左右），点“自动排布”换成新排布。
- **节点与外观**（`canvas/src/index.jsx`、`canvas.css`）：
  - 节点固定 220×96。左侧色条表示怎么判断完成：绿是画面识别，橙是只认人工确认，灰是未配置识别。
  - 节点内容从上到下：动作和完成要求、14px 标题、最多 3 个位置标签（多的显示 +N）、判断方式。错误和提示改成右上角的角标。
  - 回放页按内核状态给色条和边框上色。
  - 连接点平时隐藏，悬停或选中时才出现。
  - 缩放按钮、小地图、背景、连线颜色用 React Flow 12 的 CSS 变量统一成平台配色。
  - 原先压在画布上的长说明收进工具条的“?”。
- **两侧栏可收起**：动作库和右侧设置栏可以用 «／» 收成窄条，状态记在本浏览器。收起后的动作库窄条上仍有“＋”新增工步。在画布上点节点会自动展开右侧栏。1600 宽的屏幕上，两侧都收起后画布从 954px 宽变成 1418px。
- 打包：`cd prototype_sop/canvas && npm run build`，产物 `canvas.bundle.js/.css` 随仓库提交。
- **第三步（同日）**：
  - **前后链高亮**：选中节点后，它的前置链（往上所有它要等的步骤）和后续链（所有等它的步骤）连同沿途连线保持清晰（连线变蓝），其余节点和连线变淡；点画布空白处取消选中。链由 `graph_model.lineage` 计算，遇到环也能结束。
  - **节点快捷操作**：选中节点上方出现一条工具条：
    - “＋ 后续步骤”：打开向导，前置只勾本步骤，新卡片放在本卡片之后；
    - “复制”：以本步骤为底稿打开向导（`step_wizard.formFromCheck`），保留动作、对象、位置、完成条件、前置（只保留“全部”那组）和识别方式。不做修改会被重复检查拦下，要改位置或对象后才能添加；
    - “删除”：删除本步骤；卡片只剩它时连卡片一起删，以它为前置的关系一并去掉，Ctrl+Z 可撤销。工艺的最后一个工步不能删。
    - 手动摆过位置的画布里，新步骤会放在原节点旁边；没存过位置的画布直接自动排布。
  - **回放动效**：已完成步骤引出的连线变绿；进行中的步骤外圈有脉动，前置已完成、指向它的连线显示流动虚线。系统开了“减少动态效果”时不播放动画。
  - **回放时间轴改成剪辑软件式（同日）**：
    - 时间轴上方加了时间尺：按宽度自动选刻度，带时间标签的主刻度之间至少隔 64px，中间有小刻度。滚动工步行时时间尺停在顶部。
    - 时间尺上的红色播放头可以拖动；在时间尺上任意位置按下或拖动也能定位，视频画面跟着走。拖动时视频暂停，松手后若原来在播放就接着播。
    - 靠近吸附点 8px 以内自动吸到该点，播放头加粗，标签写出时间和吸到了什么（如“2b 安装螺母 · 识别结束”）。吸附点包括识别片段的起止、真值修正模式下的真值段起止（优先）和时间窗两端。
    - 拖动时按住 Alt 这一次不吸附；表头“吸附：开／关”整体开关，记在本浏览器。
    - 红线本身不挡鼠标，色块点击和真值段拖边照旧。
    - 吸附与刻度是 `replay_model.mjs` 里的纯函数（`snapPoints`、`snapTime`、`rulerTicks`），有测试。
  - **修正**：每次挂载画布都给 React Flow 一个独立的 `id`。之前编辑页和回放页的画布在同一页面里共用默认 id，后挂上的那个可能量不到连接点，连线就画不出来。

## YOLO11n小样本试训

已完成首轮零件／工具模型试训：3张图片、27个框、13类对象，CPU训练60轮，保留YOLO11n预训练骨干的前10层。报告在 `outputs/detector_trial_20261013_02/report.md`，试训权重在同目录的 `fit/weights/last.pt`。第一次尝试因进度回调格式不兼容在第1轮后中断，保留在 `outputs/detector_trial_20261013_01`。

训练图回看在置信度0.25、同类别且IoU至少0.5的条件下匹配了27/27个框；额外8帧仅作同视频未标注预览。已经观察到竖直力矩扳手漏检和帽子误检为油箱，当前模型不能用于实际工序验收。框架的val目录与训练图片相同，其val指标只用于训练回看；没有独立验证或测试准确率。动作LSTM尚未按实际工序训练，现有SOP报告仍基于人工初核。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-detector.txt
.\.venv\Scripts\python.exe train_detector_trial.py --seed data\object_seed_v3 --output outputs\detector_trial_new
```

检测依赖单独记录在 `requirements-detector.txt`，没有改变现有手部环境的Torch、NumPy和MediaPipe版本。脚本核对种子图哈希、类别与框，拒绝待确认数据，所有输出写入新目录。训练不覆盖已有手部模型，检测结果也不自动计圈或判定工步完成。

### 追加试验与整轮复核（2026-10-13）

已补充助手逐图核对的工具姿态、截断酒精瓶及帽子负样本，最大版本共9张图片、47个框；原3张用户标注保持不变。新增标注记录来源时间、原图指纹、裁剪位置及标注来源，没有将模型预测自动当作真值。数据在 `data/object_expanded_v1`、`v2`、`v3`，分别用于普通扩充、追加姿态、保留原图尺度的试验。

追加完成三组训练（60、80、80轮），汇总见 `outputs/detector_expansion_20261013/report.md`。186、248、334秒的原图始终未进入这些训练，按指定类别诊断；这些画面根据已知问题选自同一录像，用于调试和比较，不能当独立测试集。帽子误检在部分版本消失，竖直扳手与边缘酒精瓶仍不稳定，整轮还发现扳手被误认油箱，当前各版本均未达到工序验收条件。

`outputs/oil_tank_detection_20261013_02/report.md` 包含02:30–05:45整轮98张抽帧的检测图、时间表和原始预测，使用03号试验权重作为复核参照，不代表选择了生产模型。每图预测框数不等于实际件数；没有转成SOP完成事件。

```powershell
.\.venv\Scripts\python.exe expand_detector_samples.py --output data\object_expanded_new --additional-poses
.\.venv\Scripts\python.exe train_detector_trial.py --seed data\object_expanded_new --output outputs\detector_expanded_new --epochs 80 --augment
.\.venv\Scripts\python.exe compare_detector_trials.py --training-manifest data\object_expanded_new\manifest.json --diagnostics data\object_expanded_new\diagnostics.json --expanded outputs\detector_expanded_new\fit\weights\last.pt --output outputs\comparison_new
.\.venv\Scripts\python.exe detect_object_review.py --output outputs\object_review_new
```

自动结束支持 `{"type": "requirements_complete"}`，仅在全部必做项完成、顺序符合且没有证据缺口时触发。当前油箱仍采用人工起止时间，未将“零件全出现”转成自动开始触发。报告仅核对流程证据，不验证实际扭矩或装配质量。

## 完整画面标注（第1批）

最新核对页和说明在 `data/object_fullframe_v2/README.md`、`data/object_fullframe_v2/标注复核.html`。已查看37张真实比例原图，完成31张训练候选、291个可见对象框、13类覆盖；186／248／334秒3张完整标注继续单独保留，244／290／296秒3张因工具严重模糊不进入训练。原3张用户图片和XML未改动。v1是确认包装身份之前的草稿，v2为当前版本。

用户确认234秒前侧组件为接头＋堵头、未装螺母；264秒包装内是油位指示器。包装本身没有标成百洁布，无法直接辨认的包裹内部身份写入上下文记录，没有把包装外框当作指示器检测框。

`training_ready` 已导出配对原图、YOLO标签和训练清单，`annotations_voc` 包含34张已核对画面的VOC标签；保留诊断与训练候选分开。像素边界、来源时间、遮挡／截断、用户确认和源文件指纹均可复查。该批次后续训练见下一节，原数据清单保持导出时状态。

```powershell
.\.venv\Scripts\python.exe build_fullframe_dataset.py --output data\object_fullframe_next
```

## 完整画面重新训练（2026-10-14，第2步）

已用31张完整画面、291个框完成两组80轮YOLO11n微调，分别冻结前10层／前4层，均保持输入640、增强设置和比较阈值不变。报告见 `outputs/detector_fullframe_summary_20261014/report.md`。同一组3张保留画面的28个参考对象，旧03号模型匹配12个；新第1组匹配22个，第2组匹配21个。第1组作为当前检测复核参照，权重为 `outputs/detector_fullframe_20261014_01/fit/weights/last.pt`，没有通过独立工序验收。

边缘酒精瓶已能识别，油箱及接头有改善；竖直扳手、手持大O型圈、被遮挡到只剩很小部分的对象仍漏检，工装存在1处定位偏差。这3张画面与训练画面时间邻近且反复用于调试、选择模型，不能当新视频的准确率。框架val仍为训练回看，未作为独立验证。

当前 `detect_object_review.py` 默认使用第1组和完整画面清单；98张整轮抽帧检测在 `outputs/oil_tank_detection_20261014_01/report.md`。`data/object_fullframe_v2/training_status.json` 记录训练及权重指纹，原用户标注、训练标签和保留诊断标签未改动。动作LSTM仍未按实际工序训练，物体检测没有转成工步完成事件。

```powershell
.\.venv\Scripts\python.exe train_detector_trial.py --seed data\object_fullframe_v2\training_ready --output outputs\detector_fullframe_new --epochs 80 --augment --freeze 10
.\.venv\Scripts\python.exe compare_detector_trials.py --training-manifest data\object_fullframe_v2\training_ready\manifest.json --diagnostics data\object_fullframe_v2\fullframe_diagnostics.json --baseline outputs\detector_trial_20261013_03\fit\weights\last.pt --expanded outputs\detector_fullframe_new\fit\weights\last.pt --output outputs\fullframe_comparison_new
```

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

规则检查步骤是否出现、是否满足已定义顺序、是否有禁止的重复，以及已设置的最短/最长时长。每种步骤使用不同标签，同步骤的多个物理位置可使用 target_id 区分。出现未知/无手/低置信度、时间覆盖缺口或必要完成证据不足时，整轮结果为 `INDETERMINATE`（证据不足），缺失步骤只能作为待复核提示。报告列出能回到原视频查看的时间范围。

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
.\.venv\Scripts\python.exe cycle_report.py --events outputs\run1\events.csv --cycles my_cycles.csv
# 区域触发
.\.venv\Scripts\python.exe cycle_report.py --events outputs\rules_run1\events.csv --tracks outputs\rules_run1\hand_tracks.csv --auto
```

单轮 `--start/--end` 的用法保持不变。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

原始代码备份在 `backups/before_sop_foundation_20261009`。RTMPose 代码、旧 CSV 和旧输出视频未被改写。早期试验脚本在 `legacy/`，旧输出视频在 `outputs/legacy_videos/`。
