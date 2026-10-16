"""Summarize the two completed full-frame trials and their fixed same-recording diagnostics."""
from collections import Counter
import json
from pathlib import Path
from types import SimpleNamespace

from compare_detector_trials import error_breakdown, scoped_counts
from train_detector_trial import sha256, write_report

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / 'outputs/detector_fullframe_summary_20261014'


def totals(comparison, model):
    counts = Counter()
    errors = Counter()
    for entry in comparison['images']:
        result = entry['models'][model]
        counts.update(result['counts'])
        diagnostic = error_breakdown(entry['ground_truth'],result['all_predictions'],entry['class_scope'])
        errors.update(diagnostic['counts'])
    return dict(counts),dict(errors)


def main():
    OUTPUT.mkdir(exist_ok=True)
    comparisons = [json.loads((ROOT/f'outputs/detector_fullframe_comparison_20261014_{index:02d}/comparison.json').read_text(encoding='utf-8'))
                   for index in (1,2)]
    for index,comparison in enumerate(comparisons,1):
        for entry in comparison['images']:
            for result in entry['models'].values():
                result['errors']=error_breakdown(entry['ground_truth'],result['all_predictions'],entry['class_scope'])
        directory=ROOT/f'outputs/detector_fullframe_comparison_20261014_{index:02d}'
        (directory/'comparison.json').write_text(json.dumps(comparison,ensure_ascii=False,indent=2),encoding='utf-8')
        report=directory/'report.md'
        report.write_text(report.read_text(encoding='utf-8').replace('首轮匹配／漏检／多余框','旧模型匹配／漏检／多余框'),encoding='utf-8')
    old_counts,old_errors = totals(comparisons[0],'baseline')
    runs = []
    for index,comparison in enumerate(comparisons,1):
        folder = ROOT/f'outputs/detector_fullframe_20261014_{index:02d}'
        protocol = json.loads((folder/'protocol.json').read_text(encoding='utf-8'))
        fit = json.loads((folder/'detection_review.json').read_text(encoding='utf-8'))
        counts,errors = totals(comparison,'expanded')
        freeze = 10 if index==1 else 4
        run = {'id':index,'freeze_layers':freeze,'epochs':80,'train_images':protocol['train_images'],
               'train_boxes':protocol['train_boxes'],'training_fit_matches':fit['matched_training_boxes'],
               'diagnostic_counts':counts,'diagnostic_errors':errors,
               'weights':str((folder/'fit/weights/last.pt').resolve()),
               'weights_sha256':sha256(folder/'fit/weights/last.pt'),
               'seed_manifest_sha256':protocol['seed_manifest_sha256']}
        runs.append(run)
        # Regenerate the narrative with the correct layer count and distinguish
        # unscored previews from the separate labelled diagnostics.
        write_report(folder,protocol,fit,folder/'fit/weights/last.pt',SimpleNamespace(epochs=80,imgsz=640,freeze=freeze,augment=True))
        lines = ['## 保留画面单独统计', '',
                 '统计与训练回看分开计算，画面仍来自同一录像；独立视频效果尚未评估。', '',
                 f'[查看旧模型与本轮的完整对比](../detector_fullframe_comparison_20261014_{index:02d}/report.md)', '']
        with (folder/'report.md').open('a',encoding='utf-8') as handle:
            handle.write('\n'+'\n'.join(lines))
    # Selection is explicitly provisional and made on reused diagnostic images.
    score = lambda r: (2*r['diagnostic_counts']['matched'])/(2*r['diagnostic_counts']['matched']+
                     r['diagnostic_counts']['missed']+r['diagnostic_counts']['extra_predictions'])
    selected = max(runs,key=score)
    selected_index = selected['id']
    selected_comparison = comparisons[selected_index-1]
    critical = []
    for time,class_id,label in ((186,12,'边缘酒精瓶'),(248,5,'竖直力矩扳手'),(334,0,'真实油箱与帽子背景')):
        item = next(e for e in selected_comparison['images'] if e['source_time_seconds']==time)
        truth = [obj for obj in item['ground_truth'] if obj['class_id']==class_id]
        old,_ = scoped_counts(truth,item['models']['baseline']['all_predictions'],[class_id],13)
        new,_ = scoped_counts(truth,item['models']['expanded']['all_predictions'],[class_id],13)
        critical.append({'time_s':time,'label':label,'old':old,'new':new})
    summary = {'purpose':'fullframe_training_and_same_recording_diagnostics', 'baseline':
               {'weights':comparisons[0]['weights']['baseline'],'counts':old_counts,'errors':old_errors},
               'runs':runs,'selected_review_trial':selected_index,'selected_review_weights':selected['weights'],
               'selection_rule':'本组重复使用的同录像诊断上的F1计数，仅用于选择复核参照，不是独立验收。',
               'production_ready':False,'independent_accuracy':None,'sop_completion_inferred':False,
               'critical_cases':critical,'diagnostics_manifest_sha256':sha256(ROOT/'data/object_fullframe_v2/fullframe_diagnostics.json')}
    (OUTPUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    lines = ['# 第2步：完整画面训练与实际检测对比', '',
             '**已完成两组80轮训练、保留画面逐类比较和整轮98张抽帧检测。当前复核参照为第1组；实际工序验收尚未通过。**', '',
             '训练使用31张完整画面、291个可见对象框、13类对象；186／248／334秒3张保留原图均未进入本批训练。两组均从YOLO11n预训练权重开始，输入640，固定置信度0.25及同类别IoU≥0.5的一对一匹配。', '',
             '## 三张保留画面的固定比较', '',
             '| 模型 | 训练图匹配 | 保留画面匹配 | 未匹配参考框 | 多余预测框 |', '|---|---:|---:|---:|---:|',
             f'| 旧模型（10月13日03号） | 本次不比较 | {old_counts["matched"]}/{old_counts["ground_truth"]} | {old_counts["missed"]} | {old_counts["extra_predictions"]} |']
    for run in runs:
        c=run['diagnostic_counts']
        lines.append(f'| [第{run["id"]}组：冻结前{run["freeze_layers"]}层](../detector_fullframe_comparison_20261014_{run["id"]:02d}/report.md) | '
                     f'{run["training_fit_matches"]}/{run["train_boxes"]} | {c["matched"]}/{c["ground_truth"]} | {c["missed"]} | {c["extra_predictions"]} |')
    lines += ['', '多余预测框包含定位偏差、重复检测和不对应参考对象的预测，不能全部等同于认错类别。',
              '3张画面来自同一录像、与训练画面时间邻近，且此前反复用于调试。本次也用于选择复核模型；这些计数不能作为新视频识别准确率。框架val目录仍为训练回看，未用其mAP作为独立效果。', '',
              '## 误差拆分', '', '| 模型 | 正确匹配 | 同类定位偏差 | 位置重合但类别不同 | 无满足条件的近邻预测 | 重复预测 | 无对应对象的预测 |', '|---|---:|---:|---:|---:|---:|---:|']
    for label,errors in [('旧模型',old_errors)]+[(f'第{run["id"]}组',run['diagnostic_errors']) for run in runs]:
        lines.append('| '+label+' | '+' | '.join(str(errors[key]) for key in
                     ('matched','localization_deviation','class_mismatch','missing_without_near_prediction','duplicate_predictions','unassociated_predictions'))+' |')
    lines += ['', '定位偏差采用同类IoU在0.1至0.5之间的一对一近邻配对；类别不一致采用不同类IoU≥0.5。它们仍不计为正确匹配。这是便于复核的几何划分，详细框与配对见JSON。', '',
              '## 重点问题', '', '| 画面 | 对象 | 旧模型 | 复核参照模型 |', '|---|---|---|---|']
    for case in critical:
        lines.append(f'| {case["time_s"]}秒 | {case["label"]} | {case["old"]["matched"]}/{case["old"]["ground_truth"]} | {case["new"]["matched"]}/{case["new"]["ground_truth"]} |')
    lines += ['', '186秒边缘酒精瓶已能匹配；248秒竖直扳手仍没有达到匹配条件。334秒真实油箱匹配，未观察到帽子被标为油箱，但工装有定位偏差，小段扳手和被遮挡酒精瓶仍漏检。手持大O型圈也未检出。',
              '这组保留图没有清晰可见的油位指示器本体参考框，因此不能用它评价指示器的泛化效果。', '',
              '## 整轮检测图与权重', '',
              f'- [复核参照模型的98张整轮检测图](../oil_tank_detection_20261014_{selected_index:02d}/report.md)。',
              f'- [第{selected_index}组权重](../detector_fullframe_20261014_{selected_index:02d}/fit/weights/last.pt)。',
              '- [第1组训练记录](../detector_fullframe_20261014_01/report.md)、[第2组训练记录](../detector_fullframe_20261014_02/report.md)。',
              '- [完整计数、选择依据和文件指纹](summary.json)。', '',
              '整轮抽帧包含训练来源，只用于复核预测稳定性。检测框数不等于安装件数，未产生工步完成事件。接下来仍需补强竖直工具、遮挡环状件和不同操作轮次，工步动作LSTM尚未按实际工序训练。', '']
    (OUTPUT/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    status = {'training_runs':runs,'selected_review_trial':selected_index,'production_ready':False,
              'data_manifest_sha256':selected['seed_manifest_sha256'],'summary_report':str((OUTPUT/'report.md').resolve()),
              'note':'数据清单中的未训练说明是导出时状态；本文件记录后续训练，原标签与清单保持不变。'}
    (ROOT/'data/object_fullframe_v2/training_status.json').write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'selected_review_trial':selected_index,'diagnostic_counts':selected['diagnostic_counts'],
                      'report':str((OUTPUT/'report.md').resolve())},ensure_ascii=False))


if __name__=='__main__':
    main()
