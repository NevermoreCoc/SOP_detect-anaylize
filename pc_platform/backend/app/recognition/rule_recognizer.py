"""Rule-based step recognition from hand regions; a baseline that needs no trained model."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from app.video.hand_tracks import extract_tracks, read_tracks, write_tracks
from app.project_config import OUTPUT_DIR, ROOT, SOP_PATH
from app.video.region_rules import dwell_intervals, frames_to_events, hand_memberships, recognize, validate_rules, write_dwell
from app.video.regions import load_regions
from app.analysis.sop_analysis import analyze_cycle, load_config, write_events, write_report

REGIONS_PATH = ROOT / 'config' / 'regions.json'
RULE_EVIDENCE = '区域规则（手腕位置）'


def load_inputs(args):
    """Validate configs before any slow video pass."""
    region_config = load_regions(args.regions)
    if args.start is not None:
        config = load_config(args.config)
        step_labels = {step['label'] for step in config['steps']}
        unknown = {rule.get('label') for rule in region_config.get('rules', [])} - step_labels
        if unknown:
            raise ValueError(f'规则中的标签 {sorted(unknown)} 不是 SOP 步骤。')
    else:
        config = json.loads(Path(args.config).read_text(encoding='utf-8-sig')) if Path(args.config).is_file() else {}
    idle = config.get('idle_label', 0)
    validate_rules(region_config, idle)
    return region_config, config, idle


def load_frames(args, output):
    if args.tracks:
        return read_tracks(args.tracks), None
    if not args.video.is_file():
        raise ValueError(f'找不到视频：{args.video}')

    def progress(idx, total):
        if idx % 300 == 0:
            print(f'已处理 {idx}/{total} 帧')

    frames, total = extract_tracks(args.video, progress)
    write_tracks(output / 'hand_tracks.csv', frames)
    return frames, total


def run(args):
    if (args.start is None) != (args.end is None):
        raise ValueError('--start 和 --end 必须一起提供（原视频秒数）。')
    region_config, config, idle = load_inputs(args)
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / 'events.csv').exists():
        raise ValueError('输出目录已有结果，请选择新的 --output 目录。')
    frames, total = load_frames(args, args.output)
    source = frames[0]['source_video']
    states = recognize(frames, region_config, idle, total)
    events = frames_to_events(frames, states)
    write_events(args.output / 'events.csv', events)
    write_dwell(args.output / 'region_dwell.csv', dwell_intervals(frames, hand_memberships(frames, region_config)))
    print(f'已保存动作片段和区域停留表：{args.output.resolve()}')
    if args.start is not None:
        result = analyze_cycle(events, config, source, args.start, args.end, evidence=RULE_EVIDENCE)
        write_report(result, args.output)
        print(f'SOP 结果：{result["status"]}；报告：{args.output.resolve() / "report.md"}')
    return frames, events


def main():
    parser = argparse.ArgumentParser(description='用手腕所在区域和停留时间识别步骤（不需要训练模型）')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--video', type=Path, help='跑 MediaPipe，并保存 hand_tracks.csv 供复用')
    source.add_argument('--tracks', type=Path, help='已有的 hand_tracks.csv 或 annotation_*.csv')
    parser.add_argument('--regions', type=Path, default=REGIONS_PATH)
    parser.add_argument('--config', type=Path, default=SOP_PATH)
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--output', type=Path, default=OUTPUT_DIR / f'rules_{datetime.now():%Y%m%d_%H%M%S_%f}')
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
