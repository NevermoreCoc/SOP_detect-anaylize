"""Compare frozen class-scoped, same-recording diagnostics; never a general accuracy claim."""
import argparse
import copy
import json
import os
from pathlib import Path

from app.training.train_detector_trial import sha256, fit_counts, iou

ROOT = Path(__file__).resolve().parent.parent.parent


def shared_diagnostics(diagnostic, baseline_names):
    """Compare shared IDs only; new classes are assessed separately."""
    expected = {item['id']: item['name'] for item in diagnostic['classes']}
    if not baseline_names or baseline_names != {i: expected[i] for i in range(len(baseline_names)) if i in expected}:
        raise ValueError('旧模型必须保持原类别编号与名称，不允许重排或换名')
    result = copy.deepcopy(diagnostic)
    for entry in result['images']:
        entry['class_scope'] = [i for i in entry['class_scope'] if i in baseline_names]
        entry['objects'] = [o for o in entry['objects'] if o['class_id'] in entry['class_scope']]
        if not entry['class_scope']:
            raise ValueError('诊断图没有新旧模型的共同类别')
    return result


def validate_diagnostics(diagnostic, training_manifest):
    classes = diagnostic['classes']
    if diagnostic['independent_test'] or diagnostic['role'] != 'same_recording_class_scoped_diagnostic':
        raise ValueError('本工具只支持明确限定范围的同录像诊断')
    if classes != training_manifest['classes']:
        raise ValueError('诊断与训练类别映射不一致')
    hashes = {digest for pair in training_manifest['accepted']
              for digest in (pair['image_sha256'], pair.get('source_frame_sha256', pair['image_sha256']))}
    for entry in diagnostic['images']:
        path = Path(entry['image'])
        if sha256(path) != entry['image_sha256']:
            raise ValueError('诊断图片发生变化')
        if entry['image_sha256'] in hashes:
            raise ValueError('诊断帧或其裁剪来源已进入训练数据')
        if not entry['class_scope'] or len(set(entry['class_scope'])) != len(entry['class_scope']):
            raise ValueError('诊断类别范围缺失或重复')
        if any(category not in range(len(classes)) for category in entry['class_scope']):
            raise ValueError('诊断类别编号无效')
        if any(obj['class_id'] not in entry['class_scope'] for obj in entry['objects']):
            raise ValueError('参考框位于诊断范围之外')


def scoped_counts(truth, predictions, scope, class_count):
    selected = [prediction for prediction in predictions if prediction['class_id'] in scope]
    counts = fit_counts(truth, selected, class_count)
    return {'ground_truth': sum(counts[index]['gt'] for index in scope),
            'matched': sum(counts[index]['matched'] for index in scope),
            'missed': sum(counts[index]['gt']-counts[index]['matched'] for index in scope),
            'extra_predictions': sum(counts[index]['predicted']-counts[index]['matched'] for index in scope)}, selected


def error_breakdown(truth, predictions, scope, threshold=.5, near_threshold=.1):
    """Separate unmatched boxes into geometric diagnostics, without changing TP counts."""
    selected = [p for p in predictions if p['class_id'] in scope]
    remaining_truth, remaining_predictions = set(range(len(truth))), set(range(len(selected)))
    pairs = {'matched': [], 'localization_deviation': [], 'class_mismatch': []}
    for index in sorted(remaining_predictions, key=lambda i:selected[i]['confidence'], reverse=True):
        prediction = selected[index]
        candidates = [(iou(prediction['bbox_xyxy'],truth[j]['bbox_xyxy']),j) for j in remaining_truth
                      if prediction['class_id']==truth[j]['class_id']]
        overlap, target = max(candidates,default=(0,-1))
        if overlap >= threshold:
            remaining_truth.remove(target)
            remaining_predictions.remove(index)
            pairs['matched'].append({'ground_truth_index':target,'prediction_index':index,'iou':overlap})
    for kind in ('localization_deviation','class_mismatch'):
        candidates = []
        for index in remaining_predictions:
            for target in remaining_truth:
                prediction, obj = selected[index], truth[target]
                overlap = iou(prediction['bbox_xyxy'],obj['bbox_xyxy'])
                same_class = prediction['class_id']==obj['class_id']
                if (kind=='localization_deviation' and same_class and near_threshold <= overlap < threshold
                        or kind=='class_mismatch' and not same_class and overlap >= threshold):
                    candidates.append((overlap,index,target))
        for overlap,index,target in sorted(candidates,reverse=True):
            if index in remaining_predictions and target in remaining_truth:
                remaining_predictions.remove(index)
                remaining_truth.remove(target)
                pairs[kind].append({'ground_truth_index':target,'prediction_index':index,'iou':overlap})
    matched_targets = [item['ground_truth_index'] for item in pairs['matched']]
    duplicates = [index for index in remaining_predictions if any(
        selected[index]['class_id']==truth[target]['class_id']
        and iou(selected[index]['bbox_xyxy'],truth[target]['bbox_xyxy']) >= threshold
        for target in matched_targets)]
    counts = {'matched':len(pairs['matched']), 'localization_deviation':len(pairs['localization_deviation']),
              'class_mismatch':len(pairs['class_mismatch']), 'missing_without_near_prediction':len(remaining_truth),
              'duplicate_predictions':len(duplicates),
              'unassociated_predictions':len(remaining_predictions)-len(duplicates)}
    return {'counts':counts,'pairs':pairs,'missing_reference_indices':sorted(remaining_truth),
            'duplicate_prediction_indices':duplicates,
            'unassociated_prediction_indices':sorted(remaining_predictions-set(duplicates)),
            'note':'几何诊断：同类IoU 0.1至0.5记定位偏差；不同类IoU≥0.5记类别不一致。不是新的正确匹配或人工完成证明。'}


def render_comparison(entry, results, classes, output):
    from PIL import Image, ImageDraw, ImageFont
    original = Image.open(entry['image']).convert('RGB')
    full_frame = len(entry['class_scope']) == len(classes)
    image_top = 210 if full_frame else 110
    canvas = Image.new('RGB', (original.width*3, original.height+image_top+95), '#f7f9fc')
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 18)
    heading = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 24)
    scope = f'完整画面{len(classes)}类对象' if full_frame else '仅评估'+'、'.join(classes[index]['display_name'] for index in entry['class_scope'])
    draw.text((15, 10), f'{entry["source_time_seconds"]}秒 · {scope}', fill='#17243b', font=heading)
    subtitle = '同一录像的保留诊断画面；不是独立视频验收；置信度≥0.25' if full_frame else '同一录像的指定问题诊断；其余类别未纳入统计；置信度≥0.25'
    draw.text((15, 44), subtitle, fill='#50617b', font=font)
    colors = ['#ef4444', '#2563eb', '#059669', '#a855f7', '#d97706', '#0891b2']
    if full_frame:
        for index, category in enumerate(classes):
            draw.text((15+(index%4)*390,75+(index//4)*25), f'{category["id"]} {category["display_name"]}',
                      fill=colors[index%len(colors)], font=font)
    panes = [('参考标注', entry['objects']), ('上一轮模型', results['baseline']['scoped_predictions']),
             ('扩充后模型', results['expanded']['scoped_predictions'])]
    for pane, (caption, objects) in enumerate(panes):
        offset = pane*original.width
        canvas.paste(original, (offset, image_top))
        draw.text((offset+15, image_top-30), caption, fill='#17243b', font=heading)
        for obj in objects:
            x1, y1, x2, y2 = obj['bbox_xyxy']
            color = colors[obj['class_id']%len(colors)] if full_frame else '#ef4444' if pane == 0 else '#2563eb'
            draw.rectangle((offset+x1, y1+image_top, offset+x2, y2+image_top), outline=color, width=3)
            if 'confidence' in obj:
                label = (str(obj['class_id'])+' ') if full_frame else ''
                draw.text((offset+x1, max(image_top, y1+image_top-22)), label+f'{obj["confidence"]:.2f}', fill=color, font=font)
            elif full_frame:
                draw.text((offset+x1,max(image_top,y1+image_top-22)),str(obj['class_id']),fill=color,font=font)
        if pane:
            count = results['baseline' if pane == 1 else 'expanded']['counts']
            draw.text((offset+15, original.height+image_top+15),
                      f'匹配 {count["matched"]}/{count["ground_truth"]}，漏检 {count["missed"]}，多余框 {count["extra_predictions"]}',
                      fill='#17243b', font=font)
    canvas.save(output)


def compare(args):
    nms = {'baseline':getattr(args, 'baseline_nms_iou', .5), 'expanded':getattr(args, 'expanded_nms_iou', .5)}
    if any(not 0 < value <= 1 for value in nms.values()):
        raise ValueError('NMS IoU必须在0至1之间')
    diagnostic = json.loads(args.diagnostics.read_text(encoding='utf-8'))
    manifest = json.loads(args.training_manifest.read_text(encoding='utf-8'))
    validate_diagnostics(diagnostic, manifest)
    if args.output.exists():
        raise ValueError('输出目录已存在，请保留旧诊断')
    args.output.mkdir(parents=True)
    config = args.output / 'runtime_settings'
    (config / 'Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR'] = str(config.resolve())
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    import torch
    torch.set_num_threads(4)
    from ultralytics import YOLO, settings
    settings.update({'sync': False})
    classes = diagnostic['classes']
    expected_names = {item['id']: item['name'] for item in classes}
    results = [{'source_time_seconds': entry['source_time_seconds'], 'class_scope': entry['class_scope'],
                'ground_truth': entry['objects'], 'source_image_sha256': entry['image_sha256'],
                'models': {}} for entry in diagnostic['images']]
    weights = {}
    for name, weight in (('baseline', args.baseline), ('expanded', args.expanded)):
        model = YOLO(str(weight))
        if name == 'baseline' and getattr(args, 'shared_classes_only', False):
            diagnostic = shared_diagnostics(diagnostic, model.names)
            for entry, result in zip(diagnostic['images'], results):
                result['class_scope'] = entry['class_scope']
                result['ground_truth'] = entry['objects']
        elif model.names != expected_names:
            raise ValueError('权重类别映射不一致')
        weights[name] = {'path': str(weight.resolve()), 'sha256': sha256(weight), 'class_names': model.names,
                         'nms_iou_threshold':nms[name]}
        for entry, result in zip(diagnostic['images'], results):
            prediction = model.predict(entry['image'], device='cpu', imgsz=640, conf=.25,
                                       iou=nms[name], max_det=50, save=False, verbose=False)[0]
            all_predictions = [{'class_id': int(box.cls.item()), 'confidence': float(box.conf.item()),
                                'bbox_xyxy': box.xyxy[0].tolist()} for box in prediction.boxes]
            counts, selected = scoped_counts(entry['objects'], all_predictions, entry['class_scope'], len(classes))
            errors = error_breakdown(entry['objects'],all_predictions,entry['class_scope'])
            if errors['counts']['matched'] != counts['matched']:
                raise ValueError('误差诊断的正确匹配数与主统计不一致')
            result['models'][name] = {'counts': counts, 'errors':errors,'per_class': fit_counts(entry['objects'],selected,len(classes)), 'scoped_predictions': selected,
                                      'all_predictions': all_predictions}
    for entry, result in zip(diagnostic['images'], results):
        preview = f'comparison_{entry["source_time_seconds"]}.png'
        render_comparison(entry, result['models'], classes, args.output / preview)
        result['preview'] = preview
    per_class = {name: [{'gt':0,'matched':0,'predicted':0} for _ in classes] for name in weights}
    for result in results:
        for name in weights:
            for category, count in zip(per_class[name],result['models'][name]['per_class']):
                for key in category:
                    category[key] += count[key]
    report = {'role': diagnostic['role'], 'independent_accuracy': None,
              'selection_note': diagnostic['selection_note'], 'confidence_threshold': .25,
              'iou_match_threshold': .5, 'weights': weights,
              'comparison_mode': 'shared_classes_only' if getattr(args, 'shared_classes_only', False) else 'all_scoped_classes',
              'training_manifest_sha256': sha256(args.training_manifest),
              'diagnostics_manifest_sha256': sha256(args.diagnostics), 'per_class':per_class,'classes':classes,'images': results}
    (args.output / 'comparison.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 旧模型与扩充后模型：保留画面检测对比', '',
             f'本轮使用{len(diagnostic["images"])}张未参与本批训练的原画面。只统计逐图核对且新旧模型都支持的类别；新增类别单独检查。',
             '同一录像、针对已知问题选择的画面，不能据此计算或宣称独立准确率。', '',
             '| 画面 | 检查对象 | 旧模型匹配／漏检／多余框 | 新模型匹配／漏检／多余框 |', '|---|---|---|---|']
    for entry, result in zip(diagnostic['images'], results):
        names = f'全画面{len(classes)}类' if len(entry['class_scope']) == len(classes) else '、'.join(classes[index]['display_name'] for index in entry['class_scope'])
        a, b = (result['models'][name]['counts'] for name in ('baseline', 'expanded'))
        label = lambda c: f'{c["matched"]}/{c["ground_truth"]} ／ {c["missed"]} ／ {c["extra_predictions"]}'
        lines.append(f'| [{entry["source_time_seconds"]}秒对比图]({result["preview"]}) | {names} | {label(a)} | {label(b)} |')
    lines += ['', '## 逐类计数', '', '| 类别 | 参考框 | 旧模型匹配／漏检／多余框 | 新模型匹配／漏检／多余框 |', '|---|---:|---|---|']
    for index, category in enumerate(classes):
        a,b = (per_class[name][index] for name in ('baseline','expanded'))
        if any(c['gt'] or c['predicted'] for c in (a,b)):
            describe = lambda c:f'{c["matched"]} ／ {c["gt"]-c["matched"]} ／ {c["predicted"]-c["matched"]}'
            lines.append(f'| {category["display_name"]} | {a["gt"]} | {describe(a)} | {describe(b)} |')
    lines += ['', '对比条件固定为置信度≥0.25、同类框IoU≥0.5；每个参考框最多匹配一次。',
              f'预测框去重阈值：旧模型NMS IoU={nms["baseline"]}，新模型NMS IoU={nms["expanded"]}；分别按各自配置比较，参考框匹配阈值相同。',
              '“多余框”表示指定类别预测框未匹配到参考框，可能来自误认、重复检测或定位偏差。',
              '相邻时刻和同一工位的画面相关性很强，最终验收仍需另一轮完整录像。', '',
              '[完整预测、权重指纹与来源记录](comparison.json)', '']
    (args.output / 'report.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'report': str((args.output / 'report.md').resolve()), 'results':
          [{'time': item['source_time_seconds'], 'counts': {key: value['counts'] for key, value in item['models'].items()}}
           for item in results]}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--diagnostics', type=Path, default=ROOT / 'data/object_fullframe_v3/fullframe_diagnostics.json')
    parser.add_argument('--training-manifest', type=Path, default=ROOT / 'data/object_fullframe_v3/training_ready/manifest.json')
    parser.add_argument('--baseline', type=Path, default=ROOT / 'outputs/detector_fullframe_20261014_01/fit/weights/last.pt')
    parser.add_argument('--expanded', type=Path, default=ROOT / 'outputs/detector_paint_20261014_01/fit/weights/last.pt')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--shared-classes-only', action=argparse.BooleanOptionalAction,default=True, help='旧模型为相同编号的类别前缀时，只比较共同类别；新增类别需另行评估')
    parser.add_argument('--baseline-nms-iou',type=float,default=.5)
    parser.add_argument('--expanded-nms-iou',type=float,default=.5)
    compare(parser.parse_args())
