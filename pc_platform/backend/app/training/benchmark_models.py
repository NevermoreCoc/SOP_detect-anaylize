"""Measure a model's inference speed on frames of a recording, on this machine's CPU.

For sizing hardware: the time of model.predict alone on frames spread over the
recording (decoding excluded), after a few warm-up frames. Not an accuracy test.

    .\\.venv\\Scripts\\python.exe benchmark_models.py --weights outputs/wrench_heads_v1_20261017/fit/weights/last.pt \\
        --video examples/input/40工位油箱组件.mp4 --frames 100 --output outputs/bench.json
"""
import argparse
import hashlib
import json
import os
import platform
import time
from pathlib import Path

import app.training.job_progress as job_progress

WARMUP = 5


def sample_frames(video, count, start_s=0.0, end_s=None):
    """`count` frames evenly spread over [start_s, end_s) of the video, read in order from the start
    (seeking in the HEVC recordings lands on the wrong frame)."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频：{video}')
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
    end_s = min(end_s or total, total)
    if end_s <= start_s:
        raise ValueError('时间段为空')
    times = [start_s + (end_s - start_s) * (k + 0.5) / count for k in range(count)]
    frames, k = [], 0
    try:
        while k < len(times) and cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t + 1e-6 < times[k]:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            frames.append(frame)
            k += 1
            job_progress.report(stage='读取画面', fraction=0.3 * k / len(times), message=f'读取画面 {k}/{len(times)}')
    finally:
        cap.release()
    if not frames:
        raise ValueError('没有读到画面')
    return frames


def percentile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def benchmark(weights, frames, imgsz=640, predict=None):
    """Milliseconds per frame of model.predict on CPU, after warm-up."""
    if predict is None:
        from ultralytics import YOLO
        model = YOLO(str(weights))
        predict = lambda frame: model.predict(frame, device='cpu', imgsz=imgsz, verbose=False)  # noqa: E731
    for frame in frames[:WARMUP]:
        predict(frame)
    times = []
    for n, frame in enumerate(frames, 1):
        start = time.perf_counter()
        predict(frame)
        times.append((time.perf_counter() - start) * 1000)
        job_progress.report(stage='测速', fraction=0.3 + 0.7 * n / len(frames), message=f'推理 {n}/{len(frames)}')
    mean = sum(times) / len(times)
    return {'frames': len(times), 'msMean': round(mean, 2), 'msP50': round(percentile(times, .5), 2),
            'msP90': round(percentile(times, .9), 2), 'msMax': round(max(times), 2), 'fps': round(1000 / mean, 2)}


def machine():
    info = {'platform': platform.platform(), 'processor': platform.processor(), 'cpuCount': os.cpu_count()}
    try:
        import torch
        info['torchThreads'] = torch.get_num_threads()
    except ImportError:
        pass
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--weights', type=Path, required=True)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--frames', type=int, default=100)
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--start', type=float, default=0.0)
    parser.add_argument('--span', type=float, default=60.0, help='从开始处取多少秒的画面（顺序解码，太长会很慢）')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 10 <= args.frames <= 1000:
        parser.error('--frames 须在 10～1000')
    if args.output.exists():
        parser.error('输出已存在')
    frames = sample_frames(args.video, args.frames, args.start, args.start + args.span)
    result = benchmark(args.weights, frames, args.imgsz)
    report = {'weights': str(args.weights), 'weightsSha256': hashlib.sha256(args.weights.read_bytes()).hexdigest(),
              'video': str(args.video), 'imgsz': args.imgsz, 'device': 'cpu', 'decodeExcluded': True,
              'machine': machine(), **result}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    job_progress.report(fraction=1.0, message=f'{result["fps"]} 帧/秒（平均 {result["msMean"]} 毫秒）', result=result)
    print(f'{result["fps"]} 帧/秒，平均 {result["msMean"]} 毫秒，P90 {result["msP90"]} 毫秒')


if __name__ == '__main__':
    main()
