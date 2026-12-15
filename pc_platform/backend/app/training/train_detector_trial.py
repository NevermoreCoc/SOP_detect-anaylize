"""Run a traceable YOLO11n seed-data trial, not an independent accuracy test."""
import argparse
import csv
from datetime import datetime
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import shutil
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent.parent


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def loss_snapshot(loss):
    """Ultralytics 8.4 returns a loss dict; older trainers return a tensor."""
    if isinstance(loss, dict):
        return {str(key): float(value) for key, value in loss.items()}
    if hasattr(loss, 'detach'):
        return loss.detach().cpu().tolist()
    return [float(value) for value in loss]


def prepare_dataset(seed, output):
    """Copy verified seed images/labels; explicitly mark validation as replay."""
    manifest = json.loads((seed / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('training_eligible_alone') is False or manifest.get('completeness') == 'partial_classes_only':
        raise ValueError('仅补充部分类别的标注不能单独训练，请先合并并复核整帧标签')
    if manifest.get('held') or manifest.get('held_object_count', 0):
        raise ValueError('种子标注仍有待确认内容，请先完成核对')
    classes = manifest['classes']
    if [c['id'] for c in classes] != list(range(len(classes))):
        raise ValueError('检测类别编号必须连续且从0开始')
    if not manifest['accepted']:
        raise ValueError('没有可用的种子图片')
    dataset = output / 'dataset'
    (dataset / 'images/train').mkdir(parents=True)
    (dataset / 'labels/train').mkdir(parents=True)
    images, observed_ids = [], set()
    for pair in manifest['accepted']:
        name = Path(pair['image']).name
        image = seed / 'images' / name
        label = seed / 'labels' / f'{Path(name).stem}.txt'
        if sha256(image) != pair['image_sha256']:
            raise ValueError(f'{name}图片已改变，与标注清单不符')
        lines = [line.split() for line in label.read_text(encoding='utf-8').splitlines() if line.strip()]
        if len(lines) != len(pair['objects']):
            raise ValueError(f'{name}导出框数量与清单不符')
        for line, obj in zip(lines, pair['objects']):
            if len(line) != 5 or int(line[0]) != obj['class_id']:
                raise ValueError(f'{name}检测标签类别与清单不符')
            values = [float(value) for value in line[1:]]
            if (not all(math.isfinite(v) and 0 <= v <= 1 for v in values)
                    or values[2] <= 0 or values[3] <= 0
                    or any(abs(a-b) > 1e-7 for a, b in zip(values, obj['yolo_xywh']))):
                raise ValueError(f'{name}检测框与清单不符')
            observed_ids.add(obj['class_id'])
        shutil.copyfile(image, dataset / 'images/train' / name)
        shutil.copyfile(label, dataset / 'labels/train' / label.name)
        images.append({'name': name, 'image_sha256': pair['image_sha256'],
                       'ground_truth': pair['objects']})
    if observed_ids != set(range(len(classes))):
        raise ValueError('本轮类别有未标注样本，不能按完整类别试训')
    # Ultralytics requires a val path, including for its final evaluation. This
    # deliberately repeats training images and is never described as holdout.
    data = {'path': str(dataset.resolve()), 'train': 'images/train', 'val': 'images/train',
            'names': {c['id']: c['name'] for c in classes}}
    import yaml
    (dataset / 'data.yaml').write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')
    protocol = {'purpose': 'seed_pipeline_trial', 'train_images': len(images),
                'train_boxes': sum(len(i['ground_truth']) for i in images), 'classes': classes,
                'seed_manifest_sha256': sha256(seed / 'manifest.json'),
                'independent_validation': False, 'independent_test': False,
                'framework_val_role': 'training_replay_only',
                'note': '框架val路径与训练图片相同，仅用于训练回看；其指标不是独立验证准确率。'}
    (output / 'protocol.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2), encoding='utf-8')
    return dataset, images, classes, protocol


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    intersection = max(0, x2-x1) * max(0, y2-y1)
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - intersection
    return intersection / union if union > 0 else 0


def fit_counts(ground_truth, predictions, class_count, threshold=.5):
    """One-to-one matches by class and IoU, for training-image diagnostics only."""
    counts = [{'gt': 0, 'matched': 0, 'predicted': 0} for _ in range(class_count)]
    for obj in ground_truth:
        counts[obj['class_id']]['gt'] += 1
    used = set()
    for prediction in sorted(predictions, key=lambda p: p['confidence'], reverse=True):
        label = prediction['class_id']
        counts[label]['predicted'] += 1
        candidates = [(iou(prediction['bbox_xyxy'], obj['bbox_xyxy']), index)
                      for index, obj in enumerate(ground_truth)
                      if obj['class_id'] == label and index not in used]
        overlap, index = max(candidates, default=(0, -1))
        if overlap >= threshold:
            used.add(index)
            counts[label]['matched'] += 1
    return counts


def render_prediction(image, predictions, classes, output, title, ground_truth=None):
    from PIL import Image, ImageDraw, ImageFont
    original = Image.open(image).convert('RGB')
    panes = 2 if ground_truth is not None else 1
    legend_width = 440
    height = max(original.height + 110, 150 + max(len(predictions), len(ground_truth or [])) * 42)
    canvas = Image.new('RGB', (original.width * panes + legend_width, height), '#f7f9fc')
    draw = ImageDraw.Draw(canvas)
    font_path = 'C:/Windows/Fonts/msyh.ttc'
    font = ImageFont.truetype(font_path, 18)
    heading = ImageFont.truetype(font_path, 23)
    draw.text((15, 12), title, fill='#17243b', font=heading)
    draw.text((15, 44), '小样本试训结果，不能作为独立准确率或工步完成证明', fill='#50617b', font=font)
    colors = ['#ef4444', '#2563eb', '#059669', '#a855f7', '#f59e0b', '#0891b2']
    groups = [(ground_truth, '参考标注')] if ground_truth is not None else []
    groups.append((predictions, '模型检测'))
    for pane, (objects, caption) in enumerate(groups):
        offset = pane * original.width
        canvas.paste(original, (offset, 105))
        draw.text((offset + 15, 76), caption, fill='#17243b', font=font)
        for index, obj in enumerate(objects, 1):
            x1, y1, x2, y2 = obj['bbox_xyxy']
            color = colors[obj['class_id'] % len(colors)]
            draw.rectangle((x1+offset, y1+105, x2+offset, y2+105), outline=color, width=2)
            draw.text((x1+offset, max(105, y1+84)), str(index), fill=color, font=font)
    legend_x = original.width * panes + 15
    draw.text((legend_x, 88), f'模型检测：{len(predictions)}个框', fill='#17243b', font=font)
    for index, obj in enumerate(predictions, 1):
        color = colors[obj['class_id'] % len(colors)]
        name = classes[obj['class_id']]['display_name']
        draw.text((legend_x, 122+(index-1)*42), f'{index} {name} {obj["confidence"]:.2f}', fill=color, font=font)
    if not predictions:
        draw.text((legend_x, 130), '未检出超过本轮阈值的对象', fill='#50617b', font=font)
    canvas.save(output)


def predict_and_report(model, output, dataset, images, classes, args):
    prediction_dir = output / 'predictions'
    prediction_dir.mkdir()
    sources = [(dataset / 'images/train' / image['name'], 'training_replay', image['ground_truth'])
               for image in images]
    train_hashes = {image['image_sha256'] for image in images}
    if args.review_frames.is_dir():
        for time in (160, 186, 224, 248, 276, 290, 318, 334):
            path = args.review_frames / f'frame_{time:07.2f}.jpg'
            if path.is_file() and sha256(path) not in train_hashes:
                sources.append((path, 'same_recording_unlabelled_preview', None))
    entries = []
    totals = [{'gt': 0, 'matched': 0, 'predicted': 0} for _ in classes]
    for path, role, truth in sources:
        result = model.predict(str(path), device='cpu', imgsz=args.imgsz, conf=.25, iou=.5,
                               max_det=50, save=False, verbose=False)[0]
        predictions = [{'class_id': int(box.cls.item()), 'class_name': classes[int(box.cls.item())]['name'],
                        'display_name': classes[int(box.cls.item())]['display_name'],
                        'confidence': float(box.conf.item()), 'bbox_xyxy': box.xyxy[0].tolist()}
                       for box in result.boxes]
        filename = f'{role}_{path.stem}.png'
        render_prediction(path, predictions, classes, prediction_dir / filename,
                          f'{path.name} · {"训练图片回看" if truth is not None else "同视频未标注画面预览"}', truth)
        entries.append({'source_image': str(path.resolve()), 'image_sha256': sha256(path), 'role': role,
                        'predictions': predictions, 'preview': f'predictions/{filename}'})
        if truth is not None:
            counts = fit_counts(truth, predictions, len(classes))
            for total, count in zip(totals, counts):
                for key in total:
                    total[key] += count[key]
    per_class = [{**category, **count, 'missed': count['gt']-count['matched'],
                  'extra_predictions': count['predicted']-count['matched']}
                 for category, count in zip(classes, totals)]
    summary = {'evaluation_role': 'training_fit_only', 'independent_accuracy': None,
               'confidence_threshold': .25, 'iou_match_threshold': .5,
               'ground_truth_boxes': sum(c['gt'] for c in totals),
               'matched_training_boxes': sum(c['matched'] for c in totals),
               'per_class': per_class, 'images': entries,
               'note': '训练图片回看只用于发现漏检、误检和标注问题；同视频未标注预览不计算准确率。'}
    (output / 'detection_review.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def write_report(output, protocol, review, weight, args):
    with (output / 'fit/results.csv').open(encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    if rows:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(8, 4))
        for key in ('train/box_loss', 'train/cls_loss', 'train/dfl_loss'):
            if key in rows[0]:
                ax.plot([int(r['epoch']) for r in rows], [float(r[key]) for r in rows], label=key)
        ax.set(xlabel='Epoch', ylabel='Loss', title='Seed-data trial: training loss')
        ax.legend()
        ax.grid(alpha=.2)
        fig.tight_layout()
        fig.savefig(output / 'training_loss.png', dpi=150)
        plt.close(fig)
    lines = ['# YOLO11n零件／工具识别：小样本试训', '',
             '**已完成试训和检测输出。这是训练流程及拟合诊断，不是独立识别效果验收。**', '',
             f'- 数据：{protocol["train_images"]}张图片、{protocol["train_boxes"]}个框、{len(protocol["classes"])}类对象。',
             f'- 模型：从YOLO11n预训练权重微调，CPU，{args.epochs}轮，输入尺寸{args.imgsz}，冻结前{getattr(args,"freeze",10)}层。',
             '- 增强：' + ('小幅旋转、缩放、平移与亮度变化；关闭翻转及拼图增强。' if getattr(args, 'augment', False) else '关闭随机图像增强，使用原始样本。'),
             '- 框架val目录与训练图片相同；results.csv中的val指标仅为训练回看，不作为正式验证指标。',
             '- 额外预览帧来自同一视频，预览中未使用参考标签计算指标；保留画面的完整标注另用于对比，独立视频效果未评估。',
             f'- [本轮权重]({weight.relative_to(output).as_posix()})，仅用于继续扩标和试验；没有替换手部动作模型。', '',
             '## 训练图片回看', '',
             f'在置信度≥0.25、同类别且IoU≥0.5的匹配条件下，训练图片上的{review["ground_truth_boxes"]}个标注框中匹配到{review["matched_training_boxes"]}个。',
             '以下数量只描述本轮训练图片，不代表新视频效果。', '',
             '| 对象 | 标注框 | 匹配框 | 漏检框 | 多余预测框 |', '|---|---:|---:|---:|---:|']
    for category in review['per_class']:
        lines.append(f'| {category["display_name"]} | {category["gt"]} | {category["matched"]} | {category["missed"]} | {category["extra_predictions"]} |')
    lines += ['', '## 检测对比图', '']
    for entry in review['images']:
        role = '训练图对比：左侧参考标注、右侧模型检测' if entry['role'] == 'training_replay' else '同视频未标注画面预览'
        lines.append(f'- [{Path(entry["source_image"]).name} · {role}]({entry["preview"]})')
    lines += ['', '## 后续需要解决的问题', '',
              '- 补充不同姿态、遮挡和不同操作轮次的样本，尤其是小零件与安装后状态。',
              '- 一张图上的一个类别样本不足以学习稳定识别，预装组件与装好螺母的组件仍可能混淆。',
              '- 零件检测仅输出类别、框和分数；不会直接宣布工步完成、计圈或判断扭矩。',
              '- 正式效果需使用未参与训练和模型选择的独立操作视频验收。', '',
              '## 可复查文件', '',
              '- [训练曲线](training_loss.png)、[训练记录](fit/results.csv)、[参数](fit/args.yaml)。',
              '- [数据与评估约定](protocol.json)、[检测明细](detection_review.json)、[运行环境](runtime.json)。']
    manual_review = output / 'manual_review.json'
    if manual_review.is_file():
        notes = json.loads(manual_review.read_text(encoding='utf-8'))
        lines += ['', '## 额外画面人工抽查', '', '以下仅为同一视频中的人工观察，不是独立准确率统计。', '']
        for observation in notes['observations']:
            lines.append(f'- [{observation["time"]}画面]({observation["preview"]})：{observation["finding"]}')
    (output / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def run(args):
    if args.epochs < 1 or args.batch < 1 or args.threads < 1 or args.imgsz < 32:
        raise ValueError('训练参数必须为有效正数')
    if getattr(args,'freeze',10) < 0:
        raise ValueError('冻结层数不能为负数')
    if args.output.exists() and any(args.output.iterdir()):
        raise ValueError('输出目录已有内容，请使用新的目录以保留已有结果')
    args.output.mkdir(parents=True, exist_ok=True)
    args.output = args.output.resolve()
    dataset, images, classes, protocol = prepare_dataset(args.seed, args.output)
    config_dir = args.output / 'runtime_settings'
    (config_dir / 'Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR'] = str(config_dir)
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    os.environ['OMP_NUM_THREADS'] = str(args.threads)
    os.environ['MKL_NUM_THREADS'] = str(args.threads)
    import torch
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    import ultralytics
    from ultralytics import YOLO, settings
    settings.update({'sync': False})
    args.model.parent.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(args.model))
    runtime = {'torch': torch.__version__, 'ultralytics': ultralytics.__version__, 'device': 'cpu',
               'pretrained_model': str(args.model.resolve()), 'pretrained_sha256': sha256(args.model),
               'versions': {name: importlib.metadata.version(name) for name in ('torchvision', 'numpy', 'pillow')},
               'started_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()}
    (args.output / 'runtime.json').write_text(json.dumps(runtime, indent=2), encoding='utf-8')

    def progress(trainer):
        value = {'epoch': trainer.epoch + 1, 'epochs': args.epochs, 'finished': False,
                 'training_loss': loss_snapshot(trainer.tloss),
                 'updated_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()}
        (args.output / 'progress.json').write_text(json.dumps(value, indent=2), encoding='utf-8')

    model.add_callback('on_fit_epoch_end', progress)
    augment = getattr(args, 'augment', False)
    model.train(data=str(dataset / 'data.yaml'), epochs=args.epochs, imgsz=args.imgsz,
                batch=args.batch, nbs=args.batch, device='cpu', workers=0, optimizer='AdamW',
                lr0=.001, lrf=.1, warmup_epochs=0, patience=0, freeze=getattr(args,'freeze',10), seed=42,
                deterministic=True, amp=False, val=False, plots=False,
                mosaic=0, mixup=0, copy_paste=0, fliplr=0, flipud=0,
                hsv_h=0, hsv_s=0, hsv_v=.15 if augment else 0,
                degrees=20 if augment else 0, translate=.08 if augment else 0, scale=.2 if augment else 0,
                save=True, project=str(args.output), name='fit', exist_ok=False)
    weight = args.output / 'fit/weights/last.pt'
    detector = YOLO(str(weight))
    expected = {c['id']: c['name'] for c in classes}
    if detector.names != expected:
        raise ValueError('训练权重的类别映射与种子资料不符')
    review = predict_and_report(detector, args.output, dataset, images, classes, args)
    write_report(args.output, protocol, review, weight, args)
    (args.output / 'progress.json').write_text(json.dumps({'finished': True, 'epoch': args.epochs,
        'epochs': args.epochs, 'report': str(args.output / 'report.md')}, indent=2), encoding='utf-8')
    print(json.dumps({'status': 'trial_complete', 'weights': str(weight),
                      'training_fit_matches': review['matched_training_boxes'],
                      'independent_accuracy': None, 'report': str(args.output / 'report.md')}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=Path, default=ROOT / 'data/object_fullframe_v3/training_ready')
    parser.add_argument('--model', type=Path, default=ROOT / 'outputs/detector_assets/yolo11n.pt')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--review-frames', type=Path, default=ROOT / 'outputs/oil_tank_review/detail')
    parser.add_argument('--epochs', type=int, default=60)
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--batch', type=int, default=3)
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--freeze', type=int, default=10, help='冻结前N层特征层，0表示全部参与微调')
    parser.add_argument('--augment', action='store_true', help='启用有限姿态与亮度变化，关闭拼图／翻转')
    run(parser.parse_args())
