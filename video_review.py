"""Create timestamped contact sheets for local video review (not recognition)."""
import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np


def extract(video, output, start, end, interval, columns=5):
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = frames / fps
    if not 0 <= start < end <= duration or interval <= 0:
        raise ValueError('抽帧范围或间隔无效')
    output.mkdir(parents=True, exist_ok=True)
    metadata = {'source_video': str(video.resolve()), 'fps': fps, 'frames': frames,
                'duration_s': duration, 'width': cap.get(cv2.CAP_PROP_FRAME_WIDTH),
                'height': cap.get(cv2.CAP_PROP_FRAME_HEIGHT), 'start_s': start,
                'end_s': end, 'interval_s': interval,
                'read_mode': 'sequential_decoded_timestamp',
                'purpose': '人工画面核对；抽帧不能证明连续动作、圈数或扭矩'}
    (output / 'metadata.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
    tiles, rows = [], []
    timestamps = list(np.arange(start, end + 1e-6, interval))
    wanted, frame_idx = 0, -1
    previous_time = -float('inf')
    while wanted < len(timestamps):
        if not cap.grab():
            raise ValueError('视频在完成抽帧前中断')
        frame_idx += 1
        actual_time = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
        if actual_time < previous_time - 1e-6:
            raise ValueError('视频时间戳倒退，不能生成可靠时间表')
        previous_time = actual_time
        timestamp = timestamps[wanted]
        if actual_time < timestamp - 1e-6:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            raise ValueError(f'无法读取第 {frame_idx} 帧')
        name = f'frame_{float(timestamp):07.2f}.jpg'
        cv2.imencode('.jpg', frame)[1].tofile(str(output / name))
        thumb = cv2.resize(frame, (272, 480))
        tile = np.full((508, 272, 3), 255, np.uint8)
        tile[28:] = thumb
        label = f'{int(timestamp)//60:02d}:{timestamp%60:05.2f}  frame {frame_idx}'
        cv2.putText(tile, label, (5, 20), cv2.FONT_HERSHEY_SIMPLEX, .46, (0, 0, 0), 1)
        tiles.append(tile)
        rows.append({'time_s': round(float(timestamp), 3), 'actual_time_s': round(actual_time, 6),
                     'frame_idx': frame_idx, 'image': name})
        wanted += 1
    cap.release()
    page_size = columns * 3
    for page, offset in enumerate(range(0, len(tiles), page_size), 1):
        subset = tiles[offset:offset + page_size]
        while len(subset) % columns:
            subset.append(np.full_like(tiles[0], 240))
        sheet = np.concatenate([np.concatenate(subset[i:i + columns], axis=1)
                                for i in range(0, len(subset), columns)], axis=0)
        cv2.imencode('.jpg', sheet)[1].tofile(str(output / f'sheet_{page:02d}.jpg'))
    with (output / 'frames.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['time_s', 'actual_time_s', 'frame_idx', 'image'])
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(metadata, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--start', type=float, required=True)
    parser.add_argument('--end', type=float, required=True)
    parser.add_argument('--interval', type=float, default=5)
    args = parser.parse_args()
    extract(args.video, args.output, args.start, args.end, args.interval)
