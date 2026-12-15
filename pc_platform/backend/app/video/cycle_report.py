"""Split a continuous video into cycles (auto triggers or manual ranges) and report every cycle."""
import argparse
from datetime import datetime
from pathlib import Path

from app.video.cycle_segmentation import (analyze_cycles, cycle_triggers, needs_tracks, read_manual_cycles, segment_cycles,
                                trigger_times, write_summary, requirement_end_times)
from app.video.hand_tracks import read_tracks
from app.project_config import OUTPUT_DIR, ROOT, SOP_PATH
from app.video.regions import load_regions
from app.analysis.sop_analysis import load_config, read_events

REGIONS_PATH = ROOT / 'config' / 'regions.json'
RULE_EVIDENCE = '区域规则（手腕位置）'


def pick_source(events, video):
    sources = sorted({event.source_video for event in events})
    if video:
        if video not in sources:
            raise ValueError(f'事件表中没有视频 {video}；现有：{sources}')
        return video
    if len(sources) != 1:
        raise ValueError(f'事件表含多个视频，请用 --video 指定其中一个：{sources}')
    return sources[0]


def run(args):
    if bool(args.cycles) == bool(args.auto):
        raise ValueError('请二选一：--auto（按 SOP 配置中的触发条件自动切分）或 --cycles 手动轮次表。')
    config = load_config(args.config)
    events = read_events(args.events)
    source = pick_source(events, args.video)
    events = [event for event in events if event.source_video == source]
    video_end = max(event.end_s for event in events)
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / 'summary.md').exists():
        raise ValueError('输出目录已有汇总报告，请选择新的 --output 目录。')
    evidence = RULE_EVIDENCE if any(event.status == 'rule' for event in events) else None
    if args.cycles:
        cycles = read_manual_cycles(args.cycles)
        summary = analyze_cycles(events, config, source, cycles, 'manual', evidence=evidence)
    else:
        region_config, frames = None, None
        start, end = cycle_triggers(config)
        if needs_tracks(start, end):
            if not args.tracks:
                raise ValueError('触发条件用到了区域，请用 --tracks 提供 hand_tracks.csv。')
            region_config = load_regions(args.regions)
            ids = {region['id'] for region in region_config['regions']}
            start, end = cycle_triggers(config, ids)
            frames = read_tracks(args.tracks)
            if frames[0]['source_video'] != source:
                raise ValueError('手腕轨迹与事件表不是同一个视频。')
        threshold = config.get('confidence_threshold', 0.7)
        starts = trigger_times(start, events, threshold, frames, region_config)
        if end and end['type'] == 'requirements_complete':
            ends = requirement_end_times(events, config, starts, video_end)
        else:
            ends = None if end is None else trigger_times(end, events, threshold, frames, region_config)
        cycles, orphans = segment_cycles(starts, ends, video_end)
        summary = analyze_cycles(events, config, source, cycles, 'auto', [start, end], orphans, evidence)
    write_summary(summary, config, args.output)
    counts = summary['counts']
    print(f'共 {summary["cycle_count"]} 轮：符合 {counts["PASS"]}，异常 {counts["FAIL"]}，需复核 {counts["INDETERMINATE"]}')
    print(f'汇总报告：{args.output.resolve() / "summary.md"}')
    return summary


def main():
    parser = argparse.ArgumentParser(description='从连续视频的动作事件表切出多轮并逐轮检查 SOP')
    parser.add_argument('--events', type=Path, required=True, help='3_inference.py 或 rule_recognizer.py 输出的 events.csv')
    parser.add_argument('--auto', action='store_true', help='按 SOP 配置 cycle 中的开始/结束触发条件自动切分')
    parser.add_argument('--cycles', type=Path, help='手动轮次表 CSV：cycle, start_s, end_s')
    parser.add_argument('--tracks', type=Path, help='hand_tracks.csv（触发条件用到区域时需要）')
    parser.add_argument('--regions', type=Path, default=REGIONS_PATH)
    parser.add_argument('--config', type=Path, default=SOP_PATH)
    parser.add_argument('--video', help='事件表含多个视频时指定 source_video')
    parser.add_argument('--output', type=Path, default=OUTPUT_DIR / f'cycles_{datetime.now():%Y%m%d_%H%M%S_%f}')
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
