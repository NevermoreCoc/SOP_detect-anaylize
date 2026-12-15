"""Draw configured regions (and a coordinate grid) on one video frame for review."""
import argparse
from pathlib import Path

from app.project_config import OUTPUT_DIR, ROOT
from app.video.regions import HANDS, load_regions, regions_containing, to_pixels, wrist

REGIONS_PATH = ROOT / 'config' / 'regions.json'
COLORS = [(0, 200, 255), (0, 220, 0), (255, 120, 0), (200, 0, 200), (0, 0, 255), (255, 255, 0)]


def read_frame(video, time_s):
    import cv2
    import math
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or fps <= 0 or total <= 0:
        cap.release()
        raise ValueError(f'无法读取视频：{video}')
    if not math.isfinite(time_s) or not 0 <= time_s < total / fps:
        cap.release()
        raise ValueError(f'时间 {time_s}s 超出视频范围（{total / fps:.2f}s）')
    # Some edited MP4s have unreliable seek indices. Read sequentially and use
    # the decoded timestamp instead of trusting the requested frame number.
    previous_time = -float('inf')
    try:
        for idx in range(total):
            if not cap.grab():
                break
            actual_time = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if actual_time < previous_time - 1e-6:
                raise ValueError('视频时间戳倒退，不能可靠定位预览帧')
            previous_time = actual_time
            if actual_time >= time_s - 1e-6:
                ok, frame = cap.retrieve()
                if ok:
                    return frame, idx
                break
    finally:
        cap.release()
    raise ValueError(f'无法读取时间 {time_s}s 对应的帧')


def draw_grid(image, step=0.1):
    import cv2
    height, width = image.shape[:2]
    count = int(round(1 / step))
    for k in range(1, count):
        x, y = int(k * step * (width - 1)), int(k * step * (height - 1))
        cv2.line(image, (x, 0), (x, height - 1), (200, 200, 200), 1)
        cv2.line(image, (0, y), (width - 1, y), (200, 200, 200), 1)
        cv2.putText(image, f'{k * step:.1f}', (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        cv2.putText(image, f'{k * step:.1f}', (2, y - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)


def draw_regions(image, regions):
    """Region names may be Chinese, which OpenCV fonts cannot draw; label with the id."""
    import cv2
    import numpy as np
    height, width = image.shape[:2]
    overlay = image.copy()
    for k, region in enumerate(regions):
        points = np.array(to_pixels(region['polygon'], width, height), dtype=np.int32)
        cv2.fillPoly(overlay, [points], COLORS[k % len(COLORS)])
    cv2.addWeighted(overlay, 0.3, image, 0.7, 0, dst=image)
    for k, region in enumerate(regions):
        points = np.array(to_pixels(region['polygon'], width, height), dtype=np.int32)
        cv2.polylines(image, [points], True, COLORS[k % len(COLORS)], 2)
        cx, cy = points.mean(axis=0).astype(int)
        cv2.putText(image, region['id'], (int(cx) - 20, int(cy)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)


def draw_hands(image, regions):
    """Run MediaPipe on this single frame and mark each wrist with the regions it is in."""
    import cv2
    from app.utils import HandProcessor
    processor = HandProcessor()
    try:
        results = processor.process_frame(image)
        metadata = processor.detection_metadata(results)
        processor.draw_landmarks(image, results)
    finally:
        processor.close()
    height, width = image.shape[:2]
    lines = []
    for hand in HANDS:
        point = wrist(metadata, hand)
        if point is None:
            lines.append(f'{hand}: not detected')
            continue
        inside = sorted(regions_containing(*point, regions))
        lines.append(f'{hand}: ({point[0]:.2f}, {point[1]:.2f}) in {inside or "none"}')
        cv2.circle(image, (int(point[0] * (width - 1)), int(point[1] * (height - 1))), 8, (0, 0, 255), -1)
    return lines


def run(args):
    import cv2
    config = load_regions(args.regions, require_confirmed=False)
    regions = config['regions']
    frame, idx = read_frame(args.video, args.time)
    if args.grid:
        draw_grid(frame)
    draw_regions(frame, regions)
    lines = draw_hands(frame, regions) if args.hands else []
    for k, line in enumerate([f'{Path(args.video).name} frame {idx} ({args.time:.2f}s)'] + lines):
        cv2.putText(frame, line, (15, 40 + 28 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    output = args.output or OUTPUT_DIR / f'roi_preview_{Path(args.video).stem}_{args.time:g}s.png'
    output.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode('.png', frame)
    if not ok:
        raise ValueError('图片编码失败')
    encoded.tofile(str(output))  # cv2.imwrite fails on non-ASCII Windows paths
    print(f'已保存：{output.resolve()}')
    for region in regions:
        print(f'  {region["id"]}: {region.get("name") or ""}')
    for line in lines:
        print(f'  {line}')
    return output


def main():
    parser = argparse.ArgumentParser(description='截取视频一帧，画出区域和坐标网格，供核对区域位置')
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--time', type=float, default=0.0, help='截取第几秒')
    parser.add_argument('--regions', type=Path, default=REGIONS_PATH)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--no-grid', dest='grid', action='store_false', help='不画 0.1 间隔的坐标网格')
    parser.add_argument('--hands', action='store_true', help='同时检测这一帧的手，标出手腕所在区域')
    args = parser.parse_args()
    if not args.video.is_file():
        parser.error(f'找不到视频：{args.video}')
    try:
        run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
