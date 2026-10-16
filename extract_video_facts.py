"""One sequential pass over a video: object detections, MediaPipe hands and pen keypoints at a fixed interval.

Every frame in range goes through MediaPipe so hand tracking stays continuous;
detections, hands and pen keypoints are saved at the sample times. Outputs use
the same JSONL formats as the step-6 tools (detections.jsonl, hands.jsonl,
pen_keypoints.jsonl).
"""
import argparse
import json
from pathlib import Path

import cv2

from object_detection_postprocess import suppress_pen_fragments
from project_config import ROOT
from train_pen_keypoints import to_record
from utils import HandProcessor

DETECTOR = ROOT / 'outputs/detector_paint_20261014_01/fit/weights/last.pt'
PEN_MODEL = ROOT / 'outputs/pen_keypoints_v2_20261016/fit/weights/last.pt'


def extract(video, start_s, end_s, interval, output):
    from ultralytics import YOLO
    detector, pen_model, hands = YOLO(str(DETECTOR)), YOLO(str(PEN_MODEL)), HandProcessor()
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    files = {name: (output / name).open('w', encoding='utf-8', newline='\n')
             for name in ('detections.jsonl', 'hands.jsonl', 'pen_keypoints.jsonl')}
    next_t, count, previous = start_s, 0, -1.0
    try:
        while cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t < start_s - 0.5:
                continue
            if t >= end_s:
                break
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            results = hands.process_frame(frame)
            if t < next_t - 1e-6:
                continue
            sample_t = round(next_t, 3)
            pred = detector.predict(frame, device='cpu', imgsz=640, conf=.25, iou=.5, max_det=50, verbose=False)[0]
            raw = [{'class_id': int(b.cls.item()), 'class_name': pred.names[int(b.cls.item())],
                    'confidence': float(b.conf.item()), 'bbox_xyxy': b.xyxy[0].tolist()} for b in pred.boxes]
            kept, removed = suppress_pen_fragments(raw)
            files['detections.jsonl'].write(json.dumps({'source_time_s': sample_t, 'frame_time_s': round(t, 6),
                                                         'predictions': kept, 'removed_pen_fragments': removed}) + '\n')
            found = [{'mediapipe_label': h.classification[0].label, 'score': h.classification[0].score,
                      'landmarks': [[p.x, p.y] for p in lm.landmark]}
                     for lm, h in zip(results.multi_hand_landmarks or [], results.multi_handedness or [])]
            files['hands.jsonl'].write(json.dumps({'source_time_s': sample_t, 'hands': found}) + '\n')
            pen = pen_model.predict(frame, device='cpu', conf=0.25, verbose=False)[0]
            files['pen_keypoints.jsonl'].write(json.dumps(to_record(sample_t, pen)) + '\n')
            count += 1
            next_t = start_s + count * interval
    finally:
        cap.release()
        hands.close()
        for handle in files.values():
            handle.close()
    meta = {'video': str(Path(video).resolve()), 'start_s': start_s, 'end_s': end_s, 'interval_s': interval,
            'samples': count, 'detector': str(DETECTOR), 'pen_model': str(PEN_MODEL), 'read_mode': 'sequential'}
    (output / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return count


def main():
    parser = argparse.ArgumentParser(description='按固定间隔提取物体检测、手部关键点与笔头关键点')
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--start', type=float, required=True)
    parser.add_argument('--end', type=float, required=True)
    parser.add_argument('--interval', type=float, default=0.1)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    args.output.mkdir(parents=True, exist_ok=True)
    try:
        count = extract(args.video, args.start, args.end, args.interval, args.output)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f'{count} 个采样点：{args.output.resolve()}')


if __name__ == '__main__':
    main()
