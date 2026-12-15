"""Traceable annotation loading, sampling, and video-level train/validation split."""
import csv
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path

from app.project_config import ANNOTATION_COLUMNS, FEATURE_COLUMNS, FEATURE_VERSION, SEQUENCE_LENGTH, sample_due


def video_id(value):
    return os.path.normcase(str(Path(value).resolve()))


def make_annotation_row(source_video, frame_idx, fps, label, features, metadata):
    """One annotation row; shared by key-press and time-table annotation."""
    row = {
        'source_video': source_video, 'frame_idx': frame_idx,
        'timestamp_s': frame_idx / fps, 'fps': fps,
        'label': label, 'feature_version': FEATURE_VERSION,
        **metadata,
    }
    row.update(zip(FEATURE_COLUMNS, features if features is not None else [0.0] * len(FEATURE_COLUMNS)))
    return row


def write_annotation_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.csv.tmp')
    with temporary.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=ANNOTATION_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def load_groups(data_dir):
    """Old CSVs remain readable for audit, but cannot prove temporal continuity."""
    groups = defaultdict(dict)
    notes = []
    for path in sorted(Path(data_dir).glob('annotation_*.csv')):
        with path.open(newline='', encoding='utf-8-sig') as handle:
            reader = csv.DictReader(handle)
            required = {'source_video', 'frame_idx', 'timestamp_s', 'fps', 'label', 'valid', 'feature_version'} | set(FEATURE_COLUMNS)
            if not required.issubset(reader.fieldnames or []):
                notes.append(f'{path.name}: 旧格式缺少来源/时间/检测状态，保留但不用于训练。')
                continue
            for line, raw in enumerate(reader, 2):
                try:
                    if not raw['source_video'].strip():
                        raise ValueError('视频来源为空')
                    row = {
                        'source_video': video_id(raw['source_video']),
                        'frame_idx': int(raw['frame_idx']), 'timestamp_s': float(raw['timestamp_s']),
                        'fps': float(raw['fps']), 'label': int(raw['label']), 'valid': int(raw['valid']),
                        'features': [float(raw[key]) for key in FEATURE_COLUMNS],
                    }
                    # Presence and absolute wrist position, used only by optional region features.
                    for side in ('left', 'right'):
                        row[f'{side}_present'] = int(raw.get(f'{side}_present') or 0)
                        for axis in ('x', 'y'):
                            value = (raw.get(f'{side}_wrist_{axis}') or '').strip()
                            row[f'{side}_wrist_{axis}'] = float(value) if value else None
                    if raw['feature_version'] != FEATURE_VERSION:
                        raise ValueError('特征版本不匹配')
                    if row['frame_idx'] < 0 or row['label'] < 0 or row['valid'] not in (0, 1):
                        raise ValueError('帧号/标签/valid 无效')
                    if not math.isfinite(row['fps']) or row['fps'] < 30 - 1e-6:
                        raise ValueError('视频帧率必须至少为统一采样率 30 FPS')
                    if not math.isfinite(row['timestamp_s']) or abs(row['timestamp_s'] - row['frame_idx'] / row['fps']) > 1e-4:
                        raise ValueError('视频时间与帧号不匹配')
                    if not all(math.isfinite(value) for value in row['features']):
                        raise ValueError('特征含空值或非有限数值')
                    if row['valid'] and not any(row['features']):
                        raise ValueError('valid=1 但特征全零')
                    key = row['source_video']
                    existing = groups[key].get(row['frame_idx'])
                    if existing is not None and existing != row:
                        raise ValueError('同一视频同一帧存在冲突标注')
                    groups[key][row['frame_idx']] = row
                except (ValueError, TypeError, KeyError) as error:
                    raise ValueError(f'{path.name} 第 {line} 行: {error}') from error
    result = {}
    for key, frames in groups.items():
        rows = [frames[idx] for idx in sorted(frames)]
        if len({row['fps'] for row in rows}) != 1:
            raise ValueError(f'{key}: 同一视频的帧率不一致')
        result[key] = rows
    return result, notes


def build_sequences(rows, length=SEQUENCE_LENGTH, extra_features=None):
    """Never cross gaps, lost-hand frames, or label boundaries.

    extra_features(row) -> list is appended to the 126 hand-shape values (e.g. regions).
    """
    sequences, labels = [], []
    run = []
    previous = None
    for row in rows:
        contiguous = previous is not None and row['frame_idx'] == previous['frame_idx'] + 1 and row['label'] == previous['label']
        if not row['valid'] or not contiguous:
            run = []
        if row['valid'] and sample_due(row['frame_idx'], row['fps']):
            run.append(row['features'] + extra_features(row) if extra_features else row['features'])
            if len(run) >= length:
                sequences.append(run[-length:])
                labels.append(row['label'])
        previous = row
    return sequences, labels


def split_by_video(groups, validation_videos):
    validation = {video_id(value) for value in validation_videos}
    missing = validation - set(groups)
    if missing:
        raise ValueError(f'验证视频没有新格式标注: {sorted(missing)}')
    train_groups = {key: rows for key, rows in groups.items() if key not in validation}
    val_groups = {key: rows for key, rows in groups.items() if key in validation}
    if not train_groups or not val_groups:
        raise ValueError('训练和验证至少各需要一个不同的视频。禁止随机拆分重叠窗口。')
    return train_groups, val_groups


def collect_sequences(groups, extra_features=None):
    features, labels = [], []
    for rows in groups.values():
        x, y = build_sequences(rows, extra_features=extra_features)
        features.extend(x)
        labels.extend(y)
    return features, labels


def audit_data(data_dir, output):
    files = []
    for path in sorted(Path(data_dir).glob('annotation_*.csv')):
        with path.open(newline='', encoding='utf-8-sig') as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
            fields = reader.fieldnames or []
        vectors = [[float(row[col]) for col in FEATURE_COLUMNS] for row in rows]
        files.append({
            'file': path.name, 'rows': len(rows), 'labels': dict(Counter(row['label'] for row in rows)),
            'all_zero_rows': sum(not any(values) for values in vectors),
            'has_traceability': {'source_video', 'frame_idx', 'timestamp_s', 'valid', 'feature_version'}.issubset(fields),
        })
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output / 'data_audit.json').write_text(json.dumps(files, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 当前标注数据检查', '', '| 文件 | 帧数 | 标签及帧数 | 全零帧 | 可追溯的新格式 |', '|---|---:|---|---:|---|']
    for item in files:
        labels = ', '.join(f'{key}: {value}' for key, value in item['labels'].items())
        lines.append(f"| {item['file']} | {item['rows']} | {labels} | {item['all_zero_rows']} | {'是' if item['has_traceability'] else '否'} |")
    lines += ['', '旧格式无法恢复视频来源、原始帧号或标注时跳过的帧；不用于新训练。',
              '全零帧不能直接解释为空闲。新格式用 valid 单独记录检测是否有效。',
              '窗口数量不是独立操作次数。新训练按来源视频分组，训练与验证不得共享视频。']
    (output / 'data_audit.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return files
