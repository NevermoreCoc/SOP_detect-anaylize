"""Per-frame hand presence and absolute wrist position for one video.

annotation_*.csv files contain the same columns, so they can be read as tracks
(for comparing rule output with manual labels). Only extract_tracks needs
OpenCV/MediaPipe, and imports them lazily.
"""
import csv
import math
from pathlib import Path

TRACK_COLUMNS = ['source_video', 'frame_idx', 'timestamp_s', 'fps', 'valid',
                 'left_present', 'right_present', 'left_wrist_x', 'left_wrist_y', 'right_wrist_x', 'right_wrist_y']


def _optional(value):
    return None if value is None or str(value).strip() == '' else float(value)


def parse_track_row(raw):
    row = {
        'source_video': raw['source_video'].strip(), 'frame_idx': int(raw['frame_idx']),
        'timestamp_s': float(raw['timestamp_s']), 'fps': float(raw['fps']), 'valid': int(raw['valid']),
        'left_present': int(raw.get('left_present') or 0), 'right_present': int(raw.get('right_present') or 0),
    }
    for key in ('left_wrist_x', 'left_wrist_y', 'right_wrist_x', 'right_wrist_y'):
        row[key] = _optional(raw.get(key))
    if not math.isfinite(row['fps']) or row['fps'] <= 0 or row['frame_idx'] < 0:
        raise ValueError('帧率或帧号无效')
    return row


def check_tracks(rows):
    if not rows:
        raise ValueError('轨迹为空。')
    if len({row['source_video'] for row in rows}) != 1 or len({row['fps'] for row in rows}) != 1:
        raise ValueError('一个轨迹文件只能包含同一视频、同一帧率。')
    indices = [row['frame_idx'] for row in rows]
    if any(b <= a for a, b in zip(indices, indices[1:])):
        raise ValueError('轨迹帧号必须严格递增且不重复。')
    return rows


def read_tracks(path):
    """Read hand_tracks.csv or an annotation_*.csv (extra columns are ignored)."""
    with Path(path).open(newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        missing = set(TRACK_COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'{Path(path).name} 缺少列: {sorted(missing)}')
        rows = []
        for line, raw in enumerate(reader, 2):
            try:
                rows.append(parse_track_row(raw))
            except (ValueError, KeyError) as error:
                raise ValueError(f'{Path(path).name} 第 {line} 行: {error}') from error
    return check_tracks(sorted(rows, key=lambda row: row['frame_idx']))


def write_tracks(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=TRACK_COLUMNS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows({key: ('' if row.get(key) is None else row[key]) for key in TRACK_COLUMNS} for row in rows)


def extract_tracks(video_path, progress=None):
    """Run MediaPipe on every frame. Returns (rows, total_frames)."""
    import cv2
    from app.utils import HandProcessor

    source = str(Path(video_path).resolve())
    cap = cv2.VideoCapture(source)
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or fps <= 0 or total <= 0:
        cap.release()
        raise ValueError(f'无法读取视频或帧率无效: {video_path}')
    processor = HandProcessor()
    rows = []
    try:
        for idx in range(total):
            ok, frame = cap.read()
            if not ok:
                raise ValueError(f'视频读取在第 {idx} 帧提前中断')
            metadata = processor.detection_metadata(processor.process_frame(frame))
            row = {'source_video': source, 'frame_idx': idx, 'timestamp_s': idx / fps, 'fps': fps}
            row.update(metadata)
            rows.append(parse_track_row({key: '' if row[key] is None else str(row[key]) for key in TRACK_COLUMNS}))
            if progress is not None:
                progress(idx, total)
    finally:
        cap.release()
        processor.close()
    return rows, total
