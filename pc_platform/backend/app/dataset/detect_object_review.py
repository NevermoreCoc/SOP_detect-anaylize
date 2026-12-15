"""Run object detection across timestamp-verified review frames, without SOP completion inference."""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path

from app.training.train_detector_trial import sha256
from app.dataset.object_detection_postprocess import suppress_pen_fragments

ROOT = Path(__file__).resolve().parent.parent.parent


def load_frames(folder):
    metadata = json.loads((folder / 'metadata.json').read_text(encoding='utf-8'))
    if metadata.get('read_mode') != 'sequential_decoded_timestamp':
        raise ValueError('只接受按视频实际时间戳顺序解码的复核帧')
    with (folder / 'frames.csv').open(encoding='utf-8-sig', newline='') as handle:
        rows = list(csv.DictReader(handle))
    previous_time = -1
    previous_frame = -1
    for row in rows:
        requested, actual = float(row['time_s']), float(row['actual_time_s'])
        index = int(row['frame_idx'])
        if actual <= previous_time or index <= previous_frame:
            raise ValueError('复核帧时间／帧编号未严格递增')
        if abs(actual-requested) > 1/metadata['fps']+.001:
            raise ValueError('复核帧时间偏差超过一帧')
        if Path(row['image']).name != row['image'] or not (folder / row['image']).is_file():
            raise ValueError('复核帧文件缺失或路径无效')
        previous_time, previous_frame = actual, index
    if not rows:
        raise ValueError('复核帧列表为空')
    return metadata, rows


def tile(path, predictions, time, font):
    from PIL import Image, ImageDraw
    source = Image.open(path).convert('RGB')
    thumb = source.resize((272, 480))
    canvas = Image.new('RGB', (272, 518), '#f7f9fc')
    canvas.paste(thumb, (0, 38))
    draw = ImageDraw.Draw(canvas)
    draw.text((8, 6), f'{int(time)//60:02d}:{time%60:05.2f} · {len(predictions)}个预测框', fill='#17243b', font=font)
    for obj in predictions:
        x1, y1, x2, y2 = obj['bbox_xyxy']
        box = (x1*272/source.width, y1*480/source.height+38,
               x2*272/source.width, y2*480/source.height+38)
        draw.rectangle(box, outline='#ef4444', width=2)
        draw.text((box[0], max(38, box[1]-16)), str(obj['class_id']), fill='#ef4444', font=font)
    return canvas


def run(args):
    nms_iou = getattr(args, 'nms_iou', .5)
    if not 0 < nms_iou <= 1:
        raise ValueError('NMS IoU必须在0至1之间')
    metadata, rows = load_frames(args.frames)
    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    classes = manifest['classes']
    pen_id = next((c['id'] for c in classes if c['name']=='paint_pen'), None)
    suppress = getattr(args,'suppress_pen_fragments',None)
    suppress = pen_id is not None if suppress is None else suppress
    if suppress and pen_id is None:
        raise ValueError('类别清单中没有油漆笔，不能启用笔局部框处理')
    if args.output.exists():
        raise ValueError('输出目录已存在，请使用新目录以保留原结果')
    args.output.mkdir(parents=True)
    config = args.output / 'runtime_settings'
    (config / 'Ultralytics').mkdir(parents=True)
    os.environ['YOLO_CONFIG_DIR'] = str(config.resolve())
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    import torch
    torch.set_num_threads(4)
    from ultralytics import YOLO, settings
    from PIL import Image, ImageDraw, ImageFont
    settings.update({'sync': False})
    model = YOLO(str(args.model))
    if model.names != {item['id']: item['name'] for item in classes}:
        raise ValueError('模型与类别清单不符')
    train_sources = {item.get('source_frame_sha256', item['image_sha256']) for item in manifest['accepted']}
    font = ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 14)
    entries, tiles = [], []
    presence = Counter()
    for row in rows:
        path = args.frames / row['image']
        result = model.predict(str(path), device='cpu', imgsz=640, conf=.25, iou=nms_iou,
                               max_det=50, save=False, verbose=False)[0]
        predictions = [{'class_id': int(box.cls.item()), 'class_name': classes[int(box.cls.item())]['name'],
                        'confidence': float(box.conf.item()), 'bbox_xyxy': box.xyxy[0].tolist()}
                       for box in result.boxes]
        raw_predictions = predictions
        predictions,removed = suppress_pen_fragments(predictions,pen_id) if suppress else (predictions,[])
        digest = sha256(path)
        entries.append({'source_time_s': float(row['actual_time_s']), 'source_frame_idx': int(row['frame_idx']),
                        'source_image': str(path.resolve()), 'image_sha256': digest,
                        'is_training_source_frame': digest in train_sources, 'predictions': predictions,
                        'raw_predictions':raw_predictions, 'removed_pen_fragments':removed})
        presence.update(set(obj['class_id'] for obj in predictions))
        tiles.append(tile(path, predictions, float(row['actual_time_s']), font))
    pages = []
    for start in range(0, len(tiles), 12):
        subset = tiles[start:start+12]
        canvas = Image.new('RGB', (816, 180+518*((len(subset)+2)//3)), '#f7f9fc')
        draw = ImageDraw.Draw(canvas)
        draw.text((12, 8), f'油箱装配检测复核 · 每{metadata["interval_s"]:g}秒抽帧 · 不能证明工步完成', fill='#17243b', font=font)
        for index, category in enumerate(classes):
            draw.text((12+(index%3)*272, 36+(index//3)*26),
                      f'{category["id"]} {category["display_name"]}', fill='#17243b', font=font)
        for index, item in enumerate(subset):
            canvas.paste(item, ((index%3)*272, 180+(index//3)*518))
        filename = f'sheet_{start//12+1:02d}.jpg'
        canvas.save(args.output / filename, quality=92)
        pages.append(filename)
    with (args.output / 'detections.jsonl').open('w', encoding='utf-8') as handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False)+'\n')
    with (args.output / 'presence.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        fieldnames = ['source_time_s', 'source_frame_idx', 'is_training_source_frame'] + [item['name'] for item in classes]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for entry in entries:
            count = Counter(obj['class_id'] for obj in entry['predictions'])
            record = {key: entry[key] for key in fieldnames[:3]}
            record.update({item['name']: count[item['id']] for item in classes})
            writer.writerow(record)
    summary = {'role': 'same_recording_sampled_detection_review', 'independent_accuracy': None,
               'source_metadata': metadata, 'source_frames_manifest_sha256': sha256(args.frames / 'frames.csv'),
               'model': str(args.model.resolve()), 'model_sha256': sha256(args.model),
               'annotation_manifest_sha256': sha256(args.manifest), 'confidence_threshold': .25,
               'nms_iou_threshold':nms_iou,
               'suppress_pen_fragments':suppress,
               'sampled_frames': len(entries), 'pages': pages,
               'class_presence_frames': {classes[index]['name']: presence[index] for index in range(len(classes))},
               'note': '存在训练来源和同录像画面。预测框数不等于零件完成数量；抽帧可能漏掉短动作，不生成SOP事件或通过结论。'}
    (args.output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 油箱装配：整轮抽帧检测复核', '',
             f'原视频{metadata["start_s"]:g}～{metadata["end_s"]:g}秒范围，每{metadata["interval_s"]:g}秒抽帧，共{len(entries)}张，使用YOLO11n试验模型。',
             '图上数字对应页首类别；仅显示置信度≥0.25的预测框。',
             '这些画面包含训练来源，未标注画面的预测也可能漏检或误检；不计算独立准确率。', '',
             '## 检测画面', '']
    lines += [f'- [第{index}页]({page})' for index, page in enumerate(pages, 1)]
    lines += ['', '## 可复查记录', '', '[逐帧检测框](detections.jsonl) · [各类别预测框数](presence.csv) · [来源与参数](summary.json)',
              '', '预测框数不是安装件数或完成次数。检测结果尚未接成工步完成判据，不能确认两圈、扭矩或全部工步完成。', '']
    (args.output / 'report.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'sampled_frames': len(entries), 'report': str((args.output / 'report.md').resolve())}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', type=Path, default=ROOT / 'outputs/oil_tank_review/detail')
    parser.add_argument('--manifest', type=Path, default=ROOT / 'data/object_fullframe_v3/training_ready/manifest.json')
    parser.add_argument('--model', type=Path, default=ROOT / 'outputs/detector_paint_20261014_01/fit/weights/last.pt')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--nms-iou',type=float,default=.5)
    parser.add_argument('--suppress-pen-fragments',action=argparse.BooleanOptionalAction,default=None,
                        help='处理笔的嵌套局部框；默认有paint_pen类别时启用，旧13类不启用')
    run(parser.parse_args())
