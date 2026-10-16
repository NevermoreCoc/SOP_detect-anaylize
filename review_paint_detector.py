"""Evaluate paint tools on frozen same-recording diagnostics, not action completion."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from compare_detector_trials import validate_diagnostics, scoped_counts, error_breakdown
from train_detector_trial import sha256, fit_counts, render_prediction
from object_detection_postprocess import suppress_pen_fragments

ROOT = Path(__file__).resolve().parent


def run(args):
    if not 0 < args.nms_iou <= 1:
        raise ValueError('NMS IoU must be between 0 and 1')
    diagnostic = json.loads(args.diagnostics.read_text(encoding='utf-8'))
    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    validate_diagnostics(diagnostic, manifest)
    if args.output.exists():
        raise FileExistsError('Refusing to overwrite diagnostics')
    args.output.mkdir(parents=True)
    settings_path = args.output / 'runtime_settings'
    (settings_path / 'Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR'] = str(settings_path.resolve())
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    import torch
    torch.set_num_threads(4)
    from ultralytics import YOLO, settings
    settings.update({'sync': False})
    model = YOLO(str(args.model))
    classes = diagnostic['classes']
    if model.names != {c['id']:c['name'] for c in classes}:
        raise ValueError('Detector class map differs from annotations')
    totals, errors = Counter(), Counter()
    per_class = [{'gt':0, 'matched':0, 'predicted':0} for _ in classes]
    entries = []
    for entry in diagnostic['images']:
        result = model.predict(entry['image'], device='cpu', imgsz=640, conf=.25,
                               iou=args.nms_iou, max_det=50, save=False, verbose=False)[0]
        predictions = [{'class_id':int(box.cls.item()), 'confidence':float(box.conf.item()),
                        'bbox_xyxy':box.xyxy[0].tolist()} for box in result.boxes]
        raw_predictions = predictions
        predictions,removed = suppress_pen_fragments(predictions) if args.suppress_pen_fragments else (predictions,[])
        counts, scoped = scoped_counts(entry['objects'], predictions, entry['class_scope'], len(classes))
        breakdown = error_breakdown(entry['objects'], predictions, entry['class_scope'])
        if breakdown['counts']['matched'] != counts['matched']:
            raise ValueError('Match statistics differ between diagnostics')
        totals.update(counts)
        errors.update(breakdown['counts'])
        for category, count in zip(per_class, fit_counts(entry['objects'],scoped,len(classes))):
            for key in category:
                category[key] += count[key]
        preview = f'paint_{entry["source_time_seconds"]}.png'
        render_prediction(entry['image'], scoped, classes, args.output / preview,
                          f'{entry["source_time_seconds"]}秒 · 训练外同录像画面：左标注、右检测', entry['objects'])
        entries.append({**entry, 'all_predictions':predictions, 'scoped_predictions':scoped,
                        'raw_predictions':raw_predictions, 'removed_pen_fragments':removed,
                        'counts':counts, 'errors':breakdown, 'preview':preview})
    report = {'role':diagnostic['role'], 'independent_accuracy':None,
              'confidence_threshold':.25, 'iou_match_threshold':.5,
              'nms_iou_threshold':args.nms_iou,
              'suppress_pen_fragments':args.suppress_pen_fragments,
              'selection_note':diagnostic['selection_note'], 'classes':classes,
              'model':str(args.model.resolve()), 'model_sha256':sha256(args.model),
              'diagnostics_manifest_sha256':sha256(args.diagnostics),
              'training_manifest_sha256':sha256(args.manifest),
              'counts':dict(totals), 'errors':dict(errors), 'per_class':per_class, 'images':entries,
              'sop_completion_inferred':False}
    (args.output / 'evaluation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    lines = ['# 油漆罐与油漆笔：训练外同录像诊断', '',
             '9张画面没有参与本轮训练；与训练画面相邻，来自同一录像，不能作为独立新视频效果。参考框在检测前人工核对并冻结。', '',
             '| 对象 | 参考框 | 匹配框 | 未匹配参考框 | 多余预测框 |', '|---|---:|---:|---:|---:|']
    for class_id in (13,14):
        c = per_class[class_id]
        lines.append(f'| {classes[class_id]["display_name"]} | {c["gt"]} | {c["matched"]} | {c["gt"]-c["matched"]} | {c["predicted"]-c["matched"]} |')
    lines += ['', '334秒用户没有笔框，342秒笔运动模糊、边界不可靠，这两张只评估油漆罐。336秒仅可见短笔段，按可辨识部分检查定位。', '',
              f'预测框去重阈值NMS IoU={args.nms_iou}；这是预测处理参数，匹配参考框的IoU阈值仍为0.5。', '',
              '匹配条件为置信度≥0.25、同类别IoU≥0.5、一对一匹配。定位偏差不会被算成正确检测。其他未标注类别不计分。', '',
              '## 逐图结果', '', '| 画面 | 匹配／参考 | 未匹配 | 多余框 | 说明 |', '|---|---:|---:|---:|---|']
    for entry in entries:
        c = entry['counts']
        lines.append(f'| [{entry["source_time_seconds"]}秒]({entry["preview"]}) | {c["matched"]}/{c["ground_truth"]} | {c["missed"]} | {c["extra_predictions"]} | {entry["note"]} |')
    lines += ['', '## 能力范围', '',
              '此模型识别罐和笔的位置。罐和笔同时出现、检测框重叠、检测到多个片段，都不直接代表蘸漆完成或三处标记完成。动作判断还需连续视频中的笔头轨迹、罐口关系及不同物理位置关联。', '',
              '[完整预测与来源记录](evaluation.json)', '']
    (args.output / 'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'counts':dict(totals), 'paint_can':per_class[13], 'paint_pen':per_class[14],
                      'report':str(args.output / 'report.md')}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--diagnostics',type=Path,default=ROOT / 'data/object_fullframe_v3/paint_diagnostics.json')
    parser.add_argument('--manifest',type=Path,default=ROOT / 'data/object_fullframe_v3/training_ready/manifest.json')
    parser.add_argument('--model',type=Path,default=ROOT / 'outputs/detector_paint_20261014_01/fit/weights/last.pt')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--nms-iou',type=float,default=.5)
    parser.add_argument('--suppress-pen-fragments',action=argparse.BooleanOptionalAction,default=True)
    run(parser.parse_args())
