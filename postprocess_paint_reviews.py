"""Apply audited pen-only nested-box suppression to cached immutable predictions."""
from collections import Counter
import copy
import csv
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from compare_detector_trials import scoped_counts, error_breakdown
from detect_object_review import tile
from object_detection_postprocess import suppress_pen_fragments
from train_detector_trial import fit_counts, render_prediction, sha256

ROOT = Path(__file__).resolve().parent
POLICY = {'name':'suppress_nested_pen_fragments','class_id':14,
          'containment_threshold':.9,'minimum_whole_to_part_confidence_ratio':.8,
          'maximum_part_to_whole_area_ratio':.7}


def main():
    source_cycle = ROOT / 'outputs/oil_tank_paint_detection_20261014_01'
    source_eval = ROOT / 'outputs/detector_paint_tools_20261014_01'
    cycle_dir = ROOT / 'outputs/oil_tank_paint_detection_20261014_03'
    eval_dir = ROOT / 'outputs/detector_paint_tools_20261014_03'
    if cycle_dir.exists() or eval_dir.exists():
        raise FileExistsError('Refusing to overwrite prior review outputs')
    cycle = json.loads((source_cycle/'summary.json').read_text(encoding='utf-8'))
    evaluation = json.loads((source_eval/'evaluation.json').read_text(encoding='utf-8'))
    classes = evaluation['classes']
    if classes[14]['name']!='paint_pen':
        raise ValueError('Wrong class map for pen-only suppression')
    raw = [json.loads(line) for line in (source_cycle/'detections.jsonl').read_text(encoding='utf-8').splitlines()]
    processed = []
    for entry in raw:
        kept,removed = suppress_pen_fragments(entry['predictions'])
        if [p for p in kept if p['class_id']!=14] != [p for p in entry['predictions'] if p['class_id']!=14]:
            raise ValueError('Non-pen predictions were changed')
        processed.append({**entry,'raw_predictions':entry['predictions'], 'predictions':kept,
                          'removed_pen_fragments':removed})
    cycle_dir.mkdir()
    eval_dir.mkdir()
    (cycle_dir/'detections.jsonl').write_text('\n'.join(json.dumps(e,ensure_ascii=False) for e in processed)+'\n',encoding='utf-8')
    with (cycle_dir/'presence.csv').open('w',encoding='utf-8-sig',newline='') as handle:
        columns = ['source_time_s','source_frame_idx','is_training_source_frame']+[c['name'] for c in classes]
        writer = csv.DictWriter(handle,fieldnames=columns)
        writer.writeheader()
        for e in processed:
            counts = Counter(p['class_id'] for p in e['predictions'])
            writer.writerow({**{k:e[k] for k in columns[:3]},**{c['name']:counts[c['id']] for c in classes}})
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc',14)
    images = [tile(e['source_image'],e['predictions'],e['source_time_s'],font) for e in processed]
    for start in range(0,len(images),12):
        subset = images[start:start+12]
        canvas = Image.new('RGB',(816,180+518*((len(subset)+2)//3)),'#f7f9fc')
        draw = ImageDraw.Draw(canvas)
        draw.text((12,8),'15类检测复核 · 笔的局部重复框已处理 · 不代表工步完成',fill='#17243b',font=font)
        for i,c in enumerate(classes):
            draw.text((12+i%3*272,36+i//3*26),f'{c["id"]} {c["display_name"]}',fill='#17243b',font=font)
        for i,img in enumerate(subset):
            canvas.paste(img,(i%3*272,180+i//3*518))
        canvas.save(cycle_dir/f'sheet_{start//12+1:02d}.jpg',quality=92)
    cycle.update(nms_iou_threshold=.5,postprocessing=POLICY,
                 derived_from=str(source_cycle/'detections.jsonl'),
                 raw_predictions_sha256=sha256(source_cycle/'detections.jsonl'),
                 removed_pen_fragment_count=sum(len(e['removed_pen_fragments']) for e in processed))
    (cycle_dir/'summary.json').write_text(json.dumps(cycle,ensure_ascii=False,indent=2),encoding='utf-8')
    (cycle_dir/'report.md').write_text((source_cycle/'report.md').read_text(encoding='utf-8')+
                                      '\n整轮预测由原始同权重输出派生，只处理油漆笔的嵌套局部框；原13类预测逐框保持一致。原始预测与移除原因保留在detections.jsonl。\n',encoding='utf-8')
    totals,errors = Counter(),Counter()
    per_class = [{'gt':0,'matched':0,'predicted':0} for _ in classes]
    for entry in evaluation['images']:
        original = entry['all_predictions']
        kept,removed = suppress_pen_fragments(original)
        entry.update(raw_predictions=original,all_predictions=kept,removed_pen_fragments=removed)
        counts,scoped = scoped_counts(entry['objects'],kept,entry['class_scope'],len(classes))
        entry.update(counts=counts,scoped_predictions=scoped,
                     errors=error_breakdown(entry['objects'],kept,entry['class_scope']))
        totals.update(counts)
        errors.update(entry['errors']['counts'])
        for c,n in zip(per_class,fit_counts(entry['objects'],scoped,len(classes))):
            for key in c:c[key]+=n[key]
        render_prediction(entry['image'],scoped,classes,eval_dir/entry['preview'],
                          f'{entry["source_time_seconds"]}秒 · 左参考标注、右笔局部框处理后检测',entry['objects'])
    evaluation.update(counts=dict(totals),errors=dict(errors),per_class=per_class,
                      nms_iou_threshold=.5,postprocessing=POLICY,
                      derived_from=str(source_eval/'evaluation.json'),
                      raw_evaluation_sha256=sha256(source_eval/'evaluation.json'))
    (eval_dir/'evaluation.json').write_text(json.dumps(evaluation,ensure_ascii=False,indent=2),encoding='utf-8')
    lines = ['# 油漆工具：笔局部重复框处理后的复核', '',
             '模型权重与训练数据未改变，原始预测NMS为0.5。只在可信整笔框与其内部局部笔框并存时保留整笔框，不限制画面只能有一支笔；原有13类逐框保持一致。', '',
             '9张训练外同录像画面、冻结参考框；同一工位相邻时刻且用于处理规则选择，不能作为独立验收。334未标笔、342模糊，这两张只评估罐。', '',
             '| 对象 | 参考框 | 匹配 | 未匹配 | 多余框 |','|---|---:|---:|---:|---:|']
    for index in (13,14):
        c=per_class[index]
        lines.append(f'| {classes[index]["display_name"]} | {c["gt"]} | {c["matched"]} | {c["gt"]-c["matched"]} | {c["predicted"]-c["matched"]} |')
    lines += ['', '| 画面 | 匹配／参考 | 未匹配 | 多余框 | 移除局部框 |','|---|---:|---:|---:|---:|']
    for e in evaluation['images']:
        c=e['counts']
        lines.append(f'| [{e["source_time_seconds"]}秒]({e["preview"]}) | {c["matched"]}/{c["ground_truth"]} | {c["missed"]} | {c["extra_predictions"]} | {len(e["removed_pen_fragments"])} |')
    lines += ['', '336秒短笔段仍漏检；340秒框偏宽、未达到IoU≥0.5，仍按定位偏差统计。罐和笔检测不证明蘸漆次数或三个不同位置标记完成。', '',
              '[全部预测、移除原因与统计](evaluation.json)', '']
    (eval_dir/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'counts':dict(totals),'paint_pen':per_class[14],
                      'removed_fragments':cycle['removed_pen_fragment_count'],'other_classes_unchanged':True}))


if __name__=='__main__':
    main()
