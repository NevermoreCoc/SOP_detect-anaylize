"""Save MediaPipe hand landmarks at the time points of saved object detections.

Frames are read sequentially and every frame in range is passed to MediaPipe
so its tracking stays continuous; landmarks are stored only at the detection
sample times. Output: one JSON line per sample with normalized 21-point hands.
"""
import argparse
import json
from pathlib import Path

import cv2

from utils import HandProcessor


def extract(video, sample_times, start_s, end_s):
    wanted = sorted(t for t in sample_times if start_s <= t < end_s)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    hands, records, index, previous = HandProcessor(), [], 0, -1.0
    try:
        while index < len(wanted):
            if not cap.grab():
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t < start_s - 0.5:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            results = hands.process_frame(frame)
            while index < len(wanted) and t >= wanted[index] - 1e-6:
                found = []
                for landmarks, handedness in zip(results.multi_hand_landmarks or [], results.multi_handedness or []):
                    found.append({'mediapipe_label': handedness.classification[0].label,
                                  'score': handedness.classification[0].score,
                                  'landmarks': [[p.x, p.y] for p in landmarks.landmark]})
                records.append({'source_time_s': wanted[index], 'frame_time_s': round(t, 6), 'hands': found})
                index += 1
    finally:
        cap.release()
        hands.close()
    return records


def main():
    parser = argparse.ArgumentParser(description='在已保存检测样本的时间点提取MediaPipe手部关键点')
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--detections', type=Path, required=True, help='detections.jsonl，取其 source_time_s')
    parser.add_argument('--start', type=float, default=0)
    parser.add_argument('--end', type=float, default=float('inf'))
    parser.add_argument('--output', type=Path, required=True, help='输出 hands.jsonl')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出文件已存在')
    times = [json.loads(line)['source_time_s'] for line in args.detections.read_text(encoding='utf-8').splitlines()
             if line.strip()]
    try:
        records = extract(args.video, times, args.start, args.end)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8', newline='\n')
    print(f'{len(records)} 个时间点，{sum(bool(r["hands"]) for r in records)} 个检测到手：{args.output.resolve()}')


if __name__ == '__main__':
    main()
