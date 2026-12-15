"""Train the paint-pen keypoint model (YOLO11n-pose) and predict tip/tail per frame.

The pose model starts from the local yolo11n detection weights (backbone
transfer, no download). With a single source recording, validation repeats the
training images: reported numbers are training replay, not accuracy.
"""
import argparse
import json
from pathlib import Path

import app.training.job_progress as job_progress
from app.project_config import ROOT

DETECTION_WEIGHTS = ROOT / 'outputs/detector_assets/yolo11n.pt'


def train(data, output, epochs, imgsz):
    from ultralytics import YOLO
    model = YOLO('yolo11n-pose.yaml').load(str(DETECTION_WEIGHTS))
    job_progress.attach_training(model, epochs)
    # ultralytics 8.4 nests a relative project under runs/pose, so pass an absolute path.
    model.train(data=str(data), epochs=epochs, imgsz=imgsz, device='cpu', project=str(Path(output).resolve()),
                name='fit', exist_ok=False, deterministic=True, amp=False, plots=False, val=True, verbose=False)
    weights = output / 'fit/weights/last.pt'
    separate_val = 'val: images/val' in Path(data).read_text(encoding='utf-8')
    note = {'weights': str(weights), 'epochs': epochs, 'imgsz': imgsz, 'data': str(data),
            'independent_accuracy': None,
            'validation_role': 'same_recording_time_block' if separate_val else 'training_replay_only'}
    (output / 'training.json').write_text(json.dumps(note, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return weights


def to_record(time_s, result):
    """Best pen of one frame: class, box confidence, [x, y, conf] for tip and tail."""
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return {'source_time_s': time_s, 'pen': None}
    i = int(boxes.conf.argmax())
    xy = result.keypoints.xy[i].tolist()
    conf = result.keypoints.conf[i].tolist() if result.keypoints.conf is not None else [None, None]
    return {'source_time_s': time_s, 'pen': {
        'cls': int(boxes.cls[i]), 'box_conf': float(boxes.conf[i]), 'box': boxes.xyxy[i].tolist(),
        'tip': [*xy[0], conf[0]], 'tail': [*xy[1], conf[1]]}}


def predict(weights, frames, output):
    from ultralytics import YOLO
    model = YOLO(str(weights))
    records = []
    for path in sorted(Path(frames).glob('frame_*.jpg')):
        result = model.predict(str(path), device='cpu', conf=0.25, verbose=False)[0]
        records.append(to_record(float(path.stem.split('_')[1]), result))
    output.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8', newline='\n')
    return records


def main():
    parser = argparse.ArgumentParser(description='训练油漆笔笔头／笔尾关键点模型，或逐帧预测')
    sub = parser.add_subparsers(dest='command', required=True)
    t = sub.add_parser('train')
    t.add_argument('--data', type=Path, required=True, help='build_pen_keypoint_dataset.py 输出目录中的 data.yaml')
    t.add_argument('--epochs', type=int, default=80)
    t.add_argument('--imgsz', type=int, default=640)
    t.add_argument('--output', type=Path, required=True)
    p = sub.add_parser('predict')
    p.add_argument('--weights', type=Path, required=True)
    p.add_argument('--frames', type=Path, required=True, help='含 frame_<秒>.jpg 的目录')
    p.add_argument('--output', type=Path, required=True, help='输出 pen_keypoints.jsonl')
    args = parser.parse_args()
    if args.output.exists() and (args.output.is_file() or any(args.output.iterdir())):
        parser.error('输出已存在')
    if args.command == 'train':
        args.output.mkdir(parents=True)
        print(f'权重：{train(args.data, args.output, args.epochs, args.imgsz)}')
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        records = predict(args.weights, args.frames, args.output)
        print(f'{len(records)} 帧，检测到笔 {sum(r["pen"] is not None for r in records)} 帧：{args.output.resolve()}')


if __name__ == '__main__':
    main()
