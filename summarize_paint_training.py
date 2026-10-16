"""Record trained paint detector, fair old-class comparison, and limitations."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from train_detector_trial import fit_counts, sha256

ROOT = Path(__file__).resolve().parent


def totals(comparison, model):
    counts = Counter()
    for entry in comparison['images']:
        counts.update(entry['models'][model]['counts'])
    return dict(counts)


def main():
    fit_dir = ROOT / 'outputs/detector_paint_20261014_01'
    manifest_path = ROOT / 'data/object_fullframe_v3/training_ready/manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    protocol = json.loads((fit_dir / 'protocol.json').read_text(encoding='utf-8'))
    fit = json.loads((fit_dir / 'detection_review.json').read_text(encoding='utf-8'))
    progress = json.loads((fit_dir / 'progress.json').read_text(encoding='utf-8'))
    tools = [json.loads((ROOT / f'outputs/detector_paint_tools_20261014_{i:02d}/evaluation.json').read_text(encoding='utf-8')) for i in (1,2,3)]
    comparisons = [json.loads((ROOT / f'outputs/detector_paint_comparison_20261014_{i:02d}/comparison.json').read_text(encoding='utf-8')) for i in (1,2)]
    cycle_dir = ROOT / 'outputs/oil_tank_paint_detection_20261014_03'
    cycle = json.loads((cycle_dir / 'summary.json').read_text(encoding='utf-8'))
    frame_predictions = {entry['source_time_s']:entry for entry in
                         map(json.loads,(cycle_dir / 'detections.jsonl').read_text(encoding='utf-8').splitlines())}
    weight = fit_dir / 'fit/weights/last.pt'
    if not progress['finished'] or progress['epoch'] != 80:
        raise ValueError('Expected completed 80-epoch training')
    if protocol['seed_manifest_sha256'] != sha256(manifest_path):
        raise ValueError('Training annotations changed since fitting')
    if len({t['diagnostics_manifest_sha256'] for t in tools})!=1:
        raise ValueError('Cannot compare postprocessing with different reference labels')
    if any(t['model_sha256'] != sha256(weight) for t in tools) or cycle['model_sha256'] != sha256(weight):
        raise ValueError('Review outputs must use the trained model')
    def canonical(predictions):
        return sorted([(p['class_id'],p['confidence'],p['bbox_xyxy']) for p in predictions], key=lambda p:(p[0],-p[1]))
    for entry in tools[2]['images']:
        if canonical(entry['all_predictions']) != canonical(frame_predictions[entry['source_time_seconds']]['predictions']):
            raise ValueError('Single-frame and cycle predictions disagree')
    postprocessed_fit = Counter()
    for entry in manifest['accepted']:
        predictions = frame_predictions[entry['source_time_seconds']]['predictions']
        for c in fit_counts(entry['objects'],predictions,len(manifest['classes'])):
            postprocessed_fit.update({'gt':c['gt'],'matched':c['matched'],'predicted':c['predicted']})
    baseline = totals(comparisons[0],'baseline')
    new = totals(comparisons[0],'expanded')
    output = ROOT / 'outputs/detector_paint_summary_20261014'
    if output.exists():
        raise FileExistsError('Refusing to overwrite completed summary')
    output.mkdir()
    summary = {'completed_at':datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
               'role':'trained_detector_candidate_for_manual_review', 'epochs':80, 'freeze_layers':10,
               'train_images':32, 'train_boxes':311, 'classes':15,
               'model':str(weight), 'model_sha256':sha256(weight),
               'manifest_sha256':sha256(manifest_path),
               'training_fit_matches_nms_05':fit['matched_training_boxes'],
               'training_replay_selected_profile':dict(postprocessed_fit),
               'shared_original_classes_baseline':baseline, 'shared_original_classes_new':new,
               'paint_diagnostics_before':tools[0]['counts'], 'paint_diagnostics_after':tools[2]['counts'],
               'rejected_nms_03_profile':tools[1]['counts'],
               'paint_can':tools[2]['per_class'][13], 'paint_pen':tools[2]['per_class'][14],
               'selected_inference_profile':{'imgsz':640,'confidence_threshold':.25,'nms_iou_threshold':.5,
                                            'suppress_pen_fragments':True,'pen_fragment_policy':cycle['postprocessing']},
               'parameter_selection_note':'较低通用去重IoU0.3误删了整笔框，未采用；选择笔的可信整框优先的嵌套局部框处理。参考框保持冻结，原13类预测逐框不变。',
               'cycle_sampled_frames':cycle['sampled_frames'],
               'independent_accuracy':None, 'production_ready':False, 'sop_completion_inferred':False,
               'single_and_cycle_outputs_equal':True}
    (output / 'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    lines = ['# 增加油漆罐与笔后的模型训练结果', '',
             '**已完成15类模型的80轮训练、训练外同录像诊断及整轮98张抽帧检测；仍属于复核用候选模型。**', '',
             '训练数据为32张完整画面、311框；原类别编号保留，新增13红色油漆罐、14油漆笔。物体编号与动作标签独立。原图、用户XML和历史模型均保留。', '',
             '## 两种新工具', '',
             '9张诊断原图没有进入本批训练。其时间与训练画面相邻，仍来自同一录像；334用户未标笔、342笔模糊，这两张仅评估罐，336按可见短笔段评估。', '',
             '| 对象 | 参考框 | 匹配 | 未匹配 | 多余框 |', '|---|---:|---:|---:|---:|']
    for label, c in [('红色油漆罐',summary['paint_can']),('油漆笔',summary['paint_pen'])]:
        lines.append(f'| {label} | {c["gt"]} | {c["matched"]} | {c["gt"]-c["matched"]} | {c["predicted"]-c["matched"]} |')
    lines += ['', '328和332秒曾把同一支笔输出为整支与局部两个框；采用可信整笔框优先的嵌套局部框处理后，两处局部重复框已移除。336秒短笔段仍漏检，340秒虽有笔预测，但框偏宽、IoU不足0.5，未计为正确匹配。', '',
              '| 推理处理设置 | 正确匹配／参考框 | 未匹配 | 多余框 |', '|---|---:|---:|---:|']
    for i, t in enumerate(tools,1):
        c = t['counts']
        label = ['原始NMS 0.5','NMS 0.3，未采用','NMS 0.5＋笔局部框处理，采用'][i-1]
        lines.append(f'| [{label}](../detector_paint_tools_20261014_{i:02d}/report.md) | {c["matched"]}/{c["ground_truth"]} | {c["missed"]} | {c["extra_predictions"]} |')
    lines += ['', '以上只描述这些诊断图，不是独立识别准确率。处理规则也使用了这些画面调整；候选配置为置信度0.25、NMS IoU0.5，再处理笔的嵌套局部框。IoU0.3误删整笔框，没有采用。参考框匹配IoU仍为0.5。', '',
              '## 原有13类是否退步', '',
              '186、248、334秒三张保留图只比较新旧模型共同支持的原13类。新增工具单独评估，不把旧模型不具备的新类别算作漏检。', '',
              '| 复核模型 | 匹配／参考框 | 未匹配 | 多余框 |', '|---|---:|---:|---:|',
              f'| 上一版13类，去重0.5 | {baseline["matched"]}/{baseline["ground_truth"]} | {baseline["missed"]} | {baseline["extra_predictions"]} |',
              f'| 新15类，去重0.5＋笔局部框处理 | {new["matched"]}/{new["ground_truth"]} | {new["missed"]} | {new["extra_predictions"]} |', '',
              '整体匹配数相同；186秒扳手定位变差，334秒遮挡酒精瓶改善。248秒竖直扳手、手持大O型圈等原问题仍未解决。两版均保留，没有把本轮结果当作正式验收。', '',
              f'训练回看在原始预测下匹配{fit["matched_training_boxes"]}/311；采用笔局部框处理的整轮输出回看训练来源时匹配{postprocessed_fit["matched"]}/311。这些训练图计数不代表新视频效果。', '',
              '## 查看结果', '',
              '- [最终设置的98张整轮检测预览](../oil_tank_paint_detection_20261014_03/report.md)。',
              '- [新工具逐图诊断](../detector_paint_tools_20261014_03/report.md)。',
              '- [原有13类逐图对比](../detector_paint_comparison_20261014_01/report.md)。',
              '- [模型权重](../detector_paint_20261014_01/fit/weights/last.pt)、[训练记录](../detector_paint_20261014_01/report.md)。', '',
              '## 下一阶段', '',
              '先补充仅露出短笔段、整笔与局部容易重复检测的样本，再从连续视频建立笔头与罐口的进出关系以及三个物理位置的关联。当前检测结果不宣布至少蘸漆一次，也不宣布三处标记完成。2秒抽帧会遗漏短动作，后续动作识别需要更密的时间序列。', '']
    (output / 'report.md').write_text('\n'.join(lines),encoding='utf-8')
    (ROOT / 'data/object_fullframe_v3/training_status.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'paint_can':summary['paint_can'],'paint_pen':summary['paint_pen'],
                      'old_classes':new,'report':str(output / 'report.md')}))


if __name__ == '__main__':
    main()
