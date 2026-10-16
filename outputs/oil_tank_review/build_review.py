"""Build review artifacts from explicitly inspected frames, not model output."""
import csv
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from sop_analysis import Event, analyze_cycle, load_config, write_events, write_report

output = Path(__file__).resolve().parent
font_path = 'C:/Windows/Fonts/msyh.ttc'
font = ImageFont.truetype(font_path, 22)
small = ImageFont.truetype(font_path, 19)
title_font = ImageFont.truetype(font_path, 30)
canvas = Image.new('RGB', (1050, 1090), '#f7f9fc')
canvas.paste(Image.open(output / 'sequential/frame_0300.00.jpg'), (25, 95))
draw = ImageDraw.Draw(canvas)
draw.text((25, 22), '油箱装配位置草图 · 05:00参考帧', fill='#17243b', font=title_font)
draw.text((25, 63), '单帧候选位置；油箱转动、机位变化后需重新定位', fill='#50617b', font=small)
points = [(1, (85, 650)), (2, (175, 524)), (3, (289, 611)), (4, (347, 510))]
legend = [
    ('油箱主体', ['环形组件及外侧安装面']),
    ('O型圈位置候选', ['环形内侧槽', '尚未确认安装位置与最终状态']),
    ('可见接头位置', ['需关联两个物理位置A、B', '另一个接头在此视角下不清楚']),
    ('油位指示器安装位置', ['伸出长条状件的根部', '用户2.jpg标注已确认零件身份']),
]
for (number, (x, y)), (title, notes) in zip(points, legend):
    x, y = x + 25, y + 95
    draw.ellipse((x - 19, y - 19, x + 19, y + 19), fill='#195ba7', outline='white', width=3)
    draw.text((x - 7, y - 16), str(number), fill='white', font=font)
    top = 150 + (number - 1) * 160
    draw.text((610, top), f'{number}  {title}', fill='#17243b', font=font)
    for index, note in enumerate(notes):
        draw.text((610, top + 40 + index * 30), note, fill='#50617b', font=small)
draw.text((610, 875), '图中编号是解释位置的标记，', fill='#50617b', font=small)
draw.text((610, 907), '不代表已识别到工步完成。', fill='#50617b', font=small)
canvas.save(output / 'position_map.png')
frame_metadata = json.loads((output / 'detail/metadata.json').read_text(encoding='utf-8'))
source_path = Path(frame_metadata['source_video'])
if not source_path.is_file():
    moved_source = ROOT / 'examples' / 'input' / source_path.name
    if moved_source.is_file():
        source_path = moved_source
source = str(source_path.resolve())
config = load_config(ROOT / 'config/sop.json')
frames = {float(row['time_s']): row for row in csv.DictReader(
    (output / 'detail/frames.csv').open(encoding='utf-8-sig'))}
# Only the inspected frame is labelled. No label is propagated to intervening
# frames, and no completion, circle count or target identity is fabricated.
samples = [(160, 13), (224, 6), (226, 6), (228, 6), (248, 6), (250, 6), (252, 6),
           (304, 7), (306, 7), (308, 7), (334, 11), (336, 11)]
events, cursor = [], 150.0
for wanted, label in samples:
    time = float(frames[wanted]['actual_time_s'])
    if time > cursor:
        events.append(Event(source, cursor, time, None, status='unknown'))
    events.append(Event(source, time, time + 1 / 30, label, status='manual'))
    cursor = time + 1 / 30
events.append(Event(source, cursor, 345, None, status='unknown'))
write_events(output / 'review_events.csv', events)
result = analyze_cycle(events, config, source, 150, 345, evidence='顺序解码抽帧人工初核；仅标注已检查帧')
write_report(result, output / 'process_report')

rows = [
    (150, 158, '0', '触摸、转动油箱环形部位', '两圈要求尚未核实；不把擦拭次数等同于检查圈数'),
    (158, 162, '5-润湿布', '由瓶中倾倒液体至百洁布', '用户明确为酒精润湿；160秒帧已标动作，完成边界仍待核对'),
    (162, 180, '', '使用百洁布擦拭油箱', '不能直接当作O型圈清洁或两圈检查完成'),
    (180, 194, '5-清洁圈', '拿取并擦拭环状件', '用户已确认百洁布和两种O型圈身份；该区间清洁目标及完成仍需逐帧核对'),
    (194, 202, '5', '在油箱内侧环形区域操作', 'O型圈安装候选；是否入槽和安装完成待确认'),
    (210, 222, '1+2a/2b', '第一个侧面位置安装预装接头组件并旋拧', '用户确认接头与堵头可预装；组件安装和螺母安装边界仍需核对'),
    (222, 230, '4a', '第一个接头位置用扳手紧固', '动作可见；物理位置编号、完成状态和扭矩未确认'),
    (230, 244, '1+2a/2b', '转动油箱后处理另一个侧面位置', '第二处组件安装与螺母安装候选；位置持续身份仍需核对'),
    (244, 254, '4a', '另一个接头位置用扳手紧固', '动作可见；不能把重复片段数量作为位置覆盖证据'),
    (254, 272, '3-准备（待确认）', '处理小环状件、指示器包装并转动油箱', '264秒用户确认手中包装内为油位指示器；区间完整操作及边界仍需核对，不直接并入油箱O型圈工步'),
    (272, 280, '5-清洁位置', '气枪朝油箱部位操作', '气枪可见；所清洁位置是否为O型圈安装位置待确认'),
    (280, 294, '3', '装入油位指示器并手工旋拧', '用户2.jpg及修正后的3.xml已确认指示器身份；具体动作边界和完成仍需核对'),
    (294, 303, '', '取用、调整扳手工具', '工具准备不等于紧固完成'),
    (303, 310, '4b', '在长条状件根部使用扳手紧固', '动作可见；10 N·m不能由视频确认'),
    (310, 322, '6-准备／蘸漆候选', '拿取漆罐并蘸漆', '用户已统一确认工具名称为油漆笔、红色油漆罐；本轮标记前至少蘸漆一次，具体动作边界仍需连续证据核对'),
    (322, 345, '6', '在多个紧固位置做标识', '三个不同位置的覆盖及最后完成时间待核实；不能按蘸漆次数计数'),
]
with (output / 'review_timeline.csv').open('w', newline='', encoding='utf-8-sig') as handle:
    writer = csv.DictWriter(handle, fieldnames=['source_video', 'cycle', 'start_s', 'end_s',
        'candidate_step_ids', 'observed_action', 'review_status', 'notes'])
    writer.writeheader()
    for start, end, ids, action, notes in rows:
        writer.writerow({'source_video': source, 'cycle': 1, 'start_s': start, 'end_s': end,
                         'candidate_step_ids': ids, 'observed_action': action,
                         'review_status': 'needs_review', 'notes': notes})
with (output / 'cycles.csv').open('w', newline='', encoding='utf-8-sig') as handle:
    writer = csv.DictWriter(handle, fieldnames=['cycle', 'start_s', 'end_s'])
    writer.writeheader()
    writer.writerow({'cycle': 1, 'start_s': 150, 'end_s': 345})

for folder in ('overview', 'before'):
    (output / folder / 'INVALID.md').write_text(
        '# 此目录的抽帧已作废\n\n早期使用随机跳转定位，实际画面与请求时间可能不符。'
        '请使用 sequential、detail、after 中顺序解码的画面。\n', encoding='utf-8')
for folder in ('sequential', 'detail', 'after'):
    path = output / folder / 'metadata.json'
    metadata = json.loads(path.read_text(encoding='utf-8'))
    metadata['read_mode'] = 'sequential_decoded_timestamp'
    if metadata['source_video'] != source:
        metadata.setdefault('original_source_video', metadata['source_video'])
        metadata['source_video'] = source
    path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')

def display(seconds):
    return f'{int(seconds)//60:02d}:{int(seconds)%60:02d}'

lines = [
    '# 油箱组件装配：视频核对与首轮流程验证', '',
    '**当前结论：证据不足，需复核。流程检查功能已经支持本工序的换序、重做、位置覆盖和全部完成判定；本视频尚不能判为合格或漏步。**', '',
    '## 来源与时间依据', '',
    f'- 视频：`{source}`。544×960，标称29.990 FPS，容器估计时长500.667秒。',
    '- 用户指定范围02:30–05:45（150–345秒）有效。',
    '- 按原始视频顺序解码，用实际解码时间戳取帧；detail/frames.csv记录请求时间、实际时间、原始帧号。',
    '- 随机跳转定位在本视频上不可靠，早期overview/before目录已标记作废。',
    '- 顺序解码确认：约05:55开始处理旁边圆盘，位于用户指定范围之后。',
    '- 原视频已移至examples/input；迁移后05:00顺序解码画面与原截图的文件哈希一致。更新路径不会将该视频视为新的独立操作样本。',
    '- 表中的范围是按2秒抽帧整理的候选操作区间，不是精确边界，也不是训练标签。', '',
    '## 候选工步时间表', '',
    '| 时间范围 | 候选工步 | 实际可见动作 | 尚不能确认的内容 |', '|---|---|---|---|',
]
for start, end, ids, action, notes in rows:
    lines.append(f'| {display(start)}–{display(end)} | {ids or "未映射"} | {action} | {notes} |')
lines += [
    '', '## 位置和识别方法', '',
    '- 已生成[05:00位置草图](position_map.png)和[区域草案](../../config/oil_tank_regions_draft.json)。草图仅用于该参考帧，尚未启用动作规则。',
    '- 油箱会被转动，机位也发生变化。coupling_A、coupling_B应绑定物理接头位置，不能始终用画面左/右代替。',
    '- 用户2.jpg已确认油位指示器及接头＋堵头＋螺母的位置；油箱O型圈安装位置仍需核对。',
    '- 原工步1和2a已合并为接头组件安装；接头＋堵头预装状态与加上螺母后的状态分别登记，不能仅凭手进入区域判定完成。',
    '- 两圈检查需要连续轨迹或人工确认后的累计圈数；清洁需区分工具和清洁目标。',
    '- 紧固与标识可以先核对工具和接触位置；扭矩结果仍由人工确认。', '',
    '## 已实现的流程规则', '',
    '- 用前置关系替代固定总顺序：同位置接头组件（含堵头）→螺母，对应安装→紧固→标识；酒精润湿百洁布→布清洁，布清洁与气枪清洁→O型圈安装。',
    '- 不等待其他位置安装完成即可紧固，所有工步允许重做。',
    '- 分别核对两个接头位置和一个指示器位置，不将重复次数当数量。',
    '- 工步5与6可换序；全部必做项完成才具备结束条件。实际开始边界仍采用用户提供的人工范围。',
    '- 新事件字段target_id、completed、completed_units分别表示物理位置、明确完成状态、人工或测量确认的累计数量。缺少这些证据则需复核。',
    '- 实际工步动作LSTM尚未训练；零件／工具YOLO11n已完成小样本试训，见[检测试训报告](../detector_trial_20261013_02/report.md)。本次SOP结果仍来自抽帧人工初核。', '',
    '## 用户图片标注', '',
    '- [最新接收报告](../../data/object_seed_v3/report.md)：三组共27个有效框、13种类别，含酒精瓶；保留两种O型圈用途、接头预装状态及指示器工装。',
    '- 第三组已重新导出；第一个框依用户确认更正为油位指示器，框坐标未改动。更正前XML已备份，当前无待确认框。',
    '- 图片身份确认不会自动补成视频工步完成证据，当前报告仍为证据不足。', '',
    '## 首轮验证文件', '',
    '- [候选时间表](review_timeline.csv)：供人工核对，不直接用于训练。',
    '- [逐帧初核事件](review_events.csv)：仅将已查看且动作明确的单帧标为manual，其余为unknown；不延伸标签或猜测完成状态。',
    '- [流程检查报告](process_report/report.md)：INDETERMINATE（证据不足）。缺少步骤的提示仅供复核，不代表已证明漏步。',
    '- [顺序抽帧总览](sequential/sheet_03.jpg)、[安装与紧固](detail/sheet_03.jpg)、[标识阶段](detail/sheet_07.jpg)。', '',
    '## 材料索引', '',
    '- SOP油箱组件装配.md：用户工艺要求及确认规则。',
    '- config/sop.json：可运行的流程规则；config/regions.json仍未确认。',
    '- 输入视频：已顺序查看0–400秒抽帧，重点核对150–345秒；400秒后未分析，属于本轮以外。',
    '- sequential/detail/after：保留时间戳的画面证据；overview/before：作废，不引用。',
]
(output / 'review.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
print(json.dumps({'status': result['status'], 'manual_frames': len(samples),
                  'candidate_intervals': len(rows), 'report': str(output / 'review.md')}, ensure_ascii=False))
