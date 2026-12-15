"""Train a small YOLO11n box detector from local weights, and predict it over a video at fixed times.

Used for the wrench-head model; the 15-class part detector stays untouched.
Predictions use the detections.jsonl format, so they can be merged with the
main detector's output by time.
"""
import argparse
import json
from pathlib import Path

import cv2

import app.training.job_progress as job_progress
from app.project_config import ROOT

DETECTION_WEIGHTS = ROOT / 'outputs/detector_assets/yolo11n.pt'


def train(data, output, epochs, imgsz):
    from ultralytics import YOLO
    model = YOLO(str(DETECTION_WEIGHTS))
    job_progress.attach_training(model, epochs)
    # ultralytics 8.4 nests a relative project under runs/, so pass an absolute path.
    model.train(data=str(data), epochs=epochs, imgsz=imgsz, device='cpu', project=str(Path(output).resolve()),
                name='fit', exist_ok=False, deterministic=True, amp=False, plots=False, val=True, verbose=False)
    separate_val = 'val: images/val' in Path(data).read_text(encoding='utf-8')
    note = {'weights': str(output / 'fit/weights/last.pt'), 'epochs': epochs, 'imgsz': imgsz, 'data': str(data),
            'independent_accuracy': None,
            'validation_role': 'same_recording_time_block' if separate_val else 'training_replay_only'}
    (output / 'training.json').write_text(json.dumps(note, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return output / 'fit/weights/last.pt'


def predict_video(weights, video, start_s, end_s, interval, output, conf=0.25):
    from ultralytics import YOLO
    model = YOLO(str(weights))
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    next_t, count, previous = start_s, 0, -1.0
    with output.open('w', encoding='utf-8', newline='\n') as handle:
        try:
            while cap.grab():
                t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                if t < previous - 1e-6:
                    raise ValueError('视频时间戳倒退')
                previous = t
                if t >= end_s:
                    break
                if t < next_t - 1e-6:
                    continue
                ok, frame = cap.retrieve()
                if not ok:
                    raise ValueError('读帧失败')
                result = model.predict(frame, device='cpu', imgsz=640, conf=conf, verbose=False)[0]
                predictions = [{'class_id': int(b.cls.item()), 'class_name': result.names[int(b.cls.item())],
                                'confidence': float(b.conf.item()), 'bbox_xyxy': b.xyxy[0].tolist()}
                               for b in result.boxes]
                handle.write(json.dumps({'source_time_s': round(next_t, 3), 'frame_time_s': round(t, 6),
                                         'predictions': predictions}) + '\n')
                count += 1
                next_t = start_s + count * interval
        finally:
            cap.release()
    return count


def main():
    parser = argparse.ArgumentParser(description='训练小型YOLO11n框检测器，或按固定间隔逐帧预测视频')
    sub = parser.add_subparsers(dest='command', required=True)
    t = sub.add_parser('train')
    t.add_argument('--data', type=Path, required=True)
    t.add_argument('--epochs', type=int, default=80)
    t.add_argument('--imgsz', type=int, default=640)
    t.add_argument('--output', type=Path, required=True)
    p = sub.add_parser('predict')
    p.add_argument('--weights', type=Path, required=True)
    p.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    p.add_argument('--start', type=float, required=True)
    p.add_argument('--end', type=float, required=True)
    p.add_argument('--interval', type=float, default=0.1)
    p.add_argument('--output', type=Path, required=True, help='输出 jsonl')
    args = parser.parse_args()
    if args.output.exists() and (args.output.is_file() or any(args.output.iterdir())):
        parser.error('输出已存在')
    if args.command == 'train':
        args.output.mkdir(parents=True)
        print(f'权重：{train(args.data, args.output, args.epochs, args.imgsz)}')
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        count = predict_video(args.weights, args.video, args.start, args.end, args.interval, args.output)
        print(f'{count} 个采样点：{args.output.resolve()}')


if __name__ == '__main__':
    main()
