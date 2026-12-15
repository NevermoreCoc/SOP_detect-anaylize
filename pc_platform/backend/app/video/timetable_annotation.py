"""Turn a per-step time table into frame-level annotations.

No computer-vision imports: the video reader and hand processor are passed in,
so the logic can be tested with fakes. Frames outside every listed interval are
not written at all; they are never filled in as idle.
"""
import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from app.dataset.annotation_data import make_annotation_row

REQUIRED_COLUMNS = {'source_video', 'cycle', 'start_s', 'end_s'}
EPS = 1e-6


@dataclass(frozen=True)
class Interval:
    source_video: str
    cycle: str
    label: int
    start_s: float
    end_s: float
    line: int


def parse_time(text):
    """Seconds as '12.5', '1:02.5' (m:s) or '0:01:02.5' (h:m:s)."""
    text = str(text).strip()
    if not text:
        raise ValueError('时间为空')
    parts = text.split(':')
    if len(parts) > 3:
        raise ValueError(f'无法识别的时间: {text}')
    seconds = 0.0
    for idx, part in enumerate(parts):
        value = float(part)
        if not math.isfinite(value) or value < 0 or (idx > 0 and value >= 60):
            raise ValueError(f'无法识别的时间: {text}')
        seconds = seconds * 60 + value
    return seconds


def name_to_label(labels):
    """Map filled-in step names from the SOP config to integer labels."""
    mapping = {}
    for key, name in (labels or {}).items():
        if isinstance(name, str) and name.strip():
            if name.strip() in mapping:
                raise ValueError(f'配置中动作名称重复: {name}')
            mapping[name.strip()] = int(key)
    return mapping


def read_timetable(path, labels=None):
    """Read and validate the table. `labels` is the config's {"0": name, ...}."""
    names = name_to_label(labels)
    intervals = []
    with Path(path).open(newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - fields
        if missing or not fields & {'step_label', 'step_name'}:
            raise ValueError(f'时间表需要列 {sorted(REQUIRED_COLUMNS)}，以及 step_label 或 step_name 之一；缺少 {sorted(missing) or "step_label/step_name"}')
        for line, row in enumerate(reader, 2):
            if not any((value or '').strip() for value in row.values()):
                continue
            try:
                source = (row['source_video'] or '').strip()
                cycle = (row['cycle'] or '').strip()
                if not source or not cycle:
                    raise ValueError('source_video 和 cycle 不能为空')
                label_text = (row.get('step_label') or '').strip()
                name = (row.get('step_name') or '').strip()
                label = int(label_text) if label_text else None
                if name:
                    if name not in names:
                        raise ValueError(f'步骤名称“{name}”不在 SOP 配置的标签表中；请先填写配置或改用 step_label')
                    if label is not None and label != names[name]:
                        raise ValueError(f'step_label={label} 与 step_name“{name}”（标签 {names[name]}）不一致')
                    label = names[name]
                if label is None or label < 0:
                    raise ValueError('缺少有效的步骤标签')
                start, end = parse_time(row['start_s']), parse_time(row['end_s'])
                if end <= start:
                    raise ValueError('end_s 必须大于 start_s')
            except (ValueError, TypeError) as error:
                raise ValueError(f'时间表第 {line} 行: {error}') from error
            intervals.append(Interval(source, cycle, label, start, end, line))
    if not intervals:
        raise ValueError('时间表没有任何有效行。')
    check_overlaps(intervals)
    return intervals


def check_overlaps(intervals):
    by_video = defaultdict(list)
    for item in intervals:
        by_video[item.source_video].append(item)
    for items in by_video.values():
        items.sort(key=lambda item: item.start_s)
        for previous, current in zip(items, items[1:]):
            if current.start_s < previous.end_s - EPS:
                raise ValueError(f'时间表第 {previous.line} 行与第 {current.line} 行时间重叠（同一视频）。')


def group_by_video(intervals):
    groups = defaultdict(list)
    for item in intervals:
        groups[item.source_video].append(item)
    return dict(groups)


def frame_labels(intervals, fps, total_frames):
    """Frames whose time idx/fps lies in [start_s, end_s). Uncovered frames are absent."""
    if not math.isfinite(fps) or fps <= 0 or total_frames <= 0:
        raise ValueError('视频帧率或帧数无效。')
    duration = total_frames / fps
    labels = {}
    for item in intervals:
        if item.end_s > duration + 1 / fps + EPS:
            raise ValueError(f'时间表第 {item.line} 行结束时间 {item.end_s:g}s 超过视频长度 {duration:.3f}s')
        first = math.ceil(item.start_s * fps - EPS)
        stop = min(math.ceil(item.end_s * fps - EPS), total_frames)
        if stop <= first:
            raise ValueError(f'时间表第 {item.line} 行时间段太短，未覆盖任何一帧')
        for idx in range(first, stop):
            labels[idx] = item.label
    return labels


def annotate_frames(reader, labels_by_frame, processor, source_video, fps, progress=None):
    """Read the video sequentially and run hand detection only on labelled frames.

    reader: grab() -> bool and read() -> (bool, frame), like cv2.VideoCapture.
    processor: process_frame / extract_features / detection_metadata / reset.
    Tracking is reset whenever labelled frames are not contiguous.
    """
    if not labels_by_frame:
        return []
    last = max(labels_by_frame)
    rows = []
    previous = None
    for idx in range(last + 1):
        if idx not in labels_by_frame:
            if not reader.grab():
                raise ValueError(f'视频读取在第 {idx} 帧提前中断')
            continue
        ok, frame = reader.read()
        if not ok:
            raise ValueError(f'视频读取在第 {idx} 帧提前中断')
        if previous is not None and idx != previous + 1:
            processor.reset()
        results = processor.process_frame(frame)
        rows.append(make_annotation_row(source_video, idx, fps, labels_by_frame[idx],
                                        processor.extract_features(results),
                                        processor.detection_metadata(results)))
        previous = idx
        if progress is not None:
            progress(idx, last)
    return rows


def summarize(rows):
    counts = defaultdict(lambda: [0, 0])
    for row in rows:
        counts[row['label']][0] += 1
        counts[row['label']][1] += int(row['valid'])
    return {label: {'frames': total, 'valid_frames': valid} for label, (total, valid) in sorted(counts.items())}
