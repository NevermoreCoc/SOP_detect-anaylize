"""Create annotation_*.csv from a step time table instead of frame-by-frame key presses."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from app.dataset.annotation_data import write_annotation_csv
from app.project_config import DATA_DIR, SAMPLE_FPS, SOP_PATH
from app.video.timetable_annotation import annotate_frames, frame_labels, group_by_video, read_timetable, summarize


def resolve_video(name, base):
    path = Path(name)
    return (path if path.is_absolute() else Path(base) / path).resolve()


def load_labels(config_path):
    if not Path(config_path).is_file():
        return {}
    return json.loads(Path(config_path).read_text(encoding='utf-8-sig')).get('labels', {})


def run(args):
    import cv2

    intervals = read_timetable(args.timetable, load_labels(args.config))
    base = args.video_dir or Path(args.timetable).resolve().parent
    stamp = f'{datetime.now():%Y%m%d_%H%M%S}'
    plans = []
    # Validate every video before the slow pass so one bad row does not waste a run.
    for name, items in group_by_video(intervals).items():
        video = resolve_video(name, base)
        if not video.is_file():
            raise ValueError(f'找不到视频: {name}（解析为 {video}）')
        cap = cv2.VideoCapture(str(video))
        fps = cap.get(cv2.CAP_PROP_FPS)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        if fps < SAMPLE_FPS - 1e-6:
            raise ValueError(f'{video.name}: 帧率 {fps:g} 低于统一采样率 {SAMPLE_FPS:g}，训练无法使用。')
        labels = frame_labels(items, fps, total)
        output = Path(args.output_dir) / f'annotation_timetable_{video.stem}_{stamp}.csv'
        if output.exists():
            raise ValueError(f'输出文件已存在: {output}')
        plans.append((video, fps, total, labels, output, items))
        cycles = sorted({item.cycle for item in items})
        print(f'{video}: {fps:g} FPS，共 {total} 帧；{len(items)} 段，{len(cycles)} 轮，'
              f'覆盖 {len(labels)} 帧（{len(labels) / total:.1%}），未覆盖帧不写入。')
    if args.dry_run:
        print('仅检查时间表（--dry-run），未运行手部检测。')
        return []

    from app.utils import HandProcessor

    written = []
    for video, fps, total, labels, output, _ in plans:
        processor = HandProcessor()
        cap = cv2.VideoCapture(str(video))
        step = max(1, int(fps * 10))

        def progress(idx, last):
            if idx % step == 0:
                print(f'  {video.name}: {idx}/{last}')

        try:
            rows = annotate_frames(cap, labels, processor, str(video), fps, progress)
        finally:
            cap.release()
            processor.close()
        write_annotation_csv(output, rows)
        written.append(output)
        for label, info in summarize(rows).items():
            print(f'  标签 {label}: {info["frames"]} 帧，检测到手 {info["valid_frames"]} 帧')
        print(f'已保存: {output}')
    return written


def main():
    parser = argparse.ArgumentParser(description='按步骤起止时间表生成逐帧标注 CSV（与 1_data_collector.py 格式相同）')
    parser.add_argument('--timetable', type=Path, required=True,
                        help='CSV 列：source_video, cycle, step_label 或 step_name, start_s, end_s')
    parser.add_argument('--config', type=Path, default=SOP_PATH, help='用 step_name 时从这里查标签')
    parser.add_argument('--video-dir', type=Path, help='相对视频路径的基准目录；默认是时间表所在目录')
    parser.add_argument('--output-dir', type=Path, default=DATA_DIR)
    parser.add_argument('--dry-run', action='store_true', help='只检查时间表和视频，不跑 MediaPipe')
    args = parser.parse_args()
    if not args.timetable.is_file():
        parser.error(f'找不到时间表: {args.timetable}')
    try:
        run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
