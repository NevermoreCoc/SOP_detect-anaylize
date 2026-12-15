"""Pick frames for wrench-head box annotation: tightening / head-change periods plus the existing training images.

New frames are read sequentially from the video at a fixed interval inside
the given time ranges; existing detector training images are copied so their
heads can be added too. Nothing is pre-labelled.
"""
import argparse
import csv
import hashlib
import shutil
from pathlib import Path

import cv2

from app.project_config import ROOT

RANGES = [(218, 232, '紧固接头（第一处）'), (242, 256, '紧固接头（第二处）'), (292, 312, '换扳头与紧固指示器')]
GUIDE = '''# 扳头框标注说明

目的：区分扭力扳手上装的是哪个扳头，并找到扳头的位置，用来判断“紧固接头”还是“紧固油位指示器”，以及扳头是否真正接触到目标。

## 标签（Makesense里新建这3个，工具选“矩形”）

| 标签 | 含义 |
|---|---|
| wrench_head_coupling | 接头／螺母用的扳头 |
| wrench_head_indicator | 油位指示器用的扳头 |
| wrench_head_unknown | 看得到扳头，但分不清是哪一个 |

规则：
1. 只框扳头本身（装在扳手上时只框头部，不框整根扳手）；扳头单独拿在手里或放在台面上也要框。
2. 两个扳头同时出现就各框一个。
3. 被手挡住一部分但仍能看出是哪个扳头，照常框可见部分。
4. 分不清是哪个扳头时用 wrench_head_unknown，这张图会被排除，不进训练。
5. 画面里看不到任何扳头，这张图什么都不标。

`图片` 里 `train_` 开头的是现有检测训练图（已标过其他零件），这次只需加扳头框；其余是新挑的画面。

## 操作步骤

1. 打开 Makesense，选择目标检测，上传 `图片` 里的全部图片。
2. 新建上面3个标签，用矩形逐张框。
3. 导出标注选 VOC XML，把导出的压缩包或XML文件放进本目录的 `标注` 文件夹。
'''


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def extract(video, times, folder):
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    wanted, saved, previous = sorted(times), {}, -1.0
    try:
        while wanted and cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t + 1e-6 < wanted[0]:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            name = f'frame_{wanted[0]:07.2f}.jpg'
            cv2.imencode('.jpg', frame)[1].tofile(str(folder / name))
            saved[wanted.pop(0)] = (name, round(t, 6))
    finally:
        cap.release()
    return saved


def sample_times(ranges, interval, skip):
    """Times every `interval` seconds inside each range, skipping times already in `skip`."""
    times, reasons = [], {}
    for start, end, reason in ranges:
        t = start
        while t < end - 1e-6:
            key = round(t, 2)
            if key not in skip and key not in reasons:
                times.append(key)
                reasons[key] = reason
            t += interval
    return times, reasons


def main():
    parser = argparse.ArgumentParser(description='挑选扳头框标注画面')
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--training', type=Path, default=ROOT / 'data/object_fullframe_v3/training_ready/images')
    parser.add_argument('--interval', type=float, default=0.8)
    parser.add_argument('--output', type=Path, default=ROOT / '图像标注_扳头')
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    images = args.output / '图片'
    images.mkdir(parents=True)
    (args.output / '标注').mkdir()
    existing = {round(float(p.stem.split('_')[1]), 2): p for p in args.training.glob('frame_*.jpg')}
    times, reasons = sample_times(RANGES, args.interval, existing)
    saved = extract(args.video, times, images)
    rows = []
    for key, source in sorted(existing.items()):
        name = f'train_{source.name}'
        shutil.copy2(source, images / name)
        rows.append([name, f'{key:.2f}', '现有检测训练图（补标扳头）', sha256(images / name)])
    for key, (name, actual) in sorted(saved.items()):
        rows.append([name, f'{key:.2f}', reasons[key], sha256(images / name)])
    with (args.output / 'selection.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['image', 'time_s', 'reason', 'sha256'])
        writer.writerows(rows)
    (args.output / '说明.md').write_text(GUIDE, encoding='utf-8', newline='\n')
    print(f'已准备 {len(rows)} 张（现有训练图 {len(existing)}，新挑 {len(saved)}）：{images.resolve()}')


if __name__ == '__main__':
    main()
