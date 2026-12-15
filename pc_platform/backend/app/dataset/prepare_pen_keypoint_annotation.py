"""Pick saved step-6 frames for pen tip/tail point annotation and write the annotation guide.

Frames are copied unchanged; nothing is pre-labelled. Selection = a fixed time
interval plus forced moments that the current box rules get wrong or cannot
see. All frames come from the one recording that already trained the
detector: a keypoint model trained on them is development-only.
"""
import argparse
import csv
import hashlib
import shutil
from pathlib import Path

from app.project_config import ROOT
from app.analysis.sop_analysis import read_events

FORCED = {'笔头搭在罐口边沿（规则误报处）': [332.0, 332.2, 332.4, 332.6, 332.8],
          '蘸漆中检测丢失': [319.4, 319.6, 319.8, 320.0],
          '标记指示器、笔被遮挡': [333.6, 334.4, 335.2, 336.0]}
NAMES = {14: '蘸漆', 11: '接头标记', 12: '指示器标记'}

GUIDE = '''# 油漆笔笔头／笔尾点标注说明

目的：训练一个能找到油漆笔笔头、并判断笔头是否没入罐内的关键点模型，用来替代“笔框碰到罐口”这条容易误报的判据。

## 标签（在Makesense里新建这4个，工具选“点”）

| 标签 | 什么时候用 | 点在哪里 |
|---|---|---|
| pen_tip | 笔头看得见 | 笔头尖端 |
| pen_tip_hidden | 笔头看不见（伸进罐里、被手或头挡住） | 笔杆消失的位置，例如笔杆进入罐口的那一点 |
| pen_tail | 笔尾看得见 | 笔尾末端 |
| pen_tail_hidden | 笔尾看不见（被手握住或出画） | 笔杆消失的位置 |

规则：
1. 每张图只标一支笔：笔头一个点（pen_tip 或 pen_tip_hidden 二选一），笔尾一个点。
2. 笔头一定要标；笔尾能判断就标，判断不了可以不标。
3. 画面里完全看不到笔，就这张图什么都不标（会作为“没有笔”的样本）。
4. 笔头刚好搭在罐口边沿、还能看见笔尖时，用 pen_tip（看得见），不要用 hidden。

## 操作步骤

1. 打开 Makesense，选择目标检测，上传 `图片` 文件夹里的全部图片。
2. 按上表新建4个标签，用“点”工具逐张点。
3. 完成后选择导出标注，点标注选单个CSV文件。
4. 把导出的CSV放进本目录的 `标注` 文件夹，告诉我即可。

`selection.csv` 列出每张图的时间、当时的人工动作和挑选原因，供标注时参考。
'''


def select(times, interval, forced):
    chosen, last = {}, None
    for t in sorted(times):
        if last is None or t - last >= interval - 1e-6:
            chosen[t], last = '等间隔', t
    for reason, values in forced.items():
        for value in values:
            nearest = min(times, key=lambda t: abs(t - value))
            if abs(nearest - value) <= 0.051:
                chosen[nearest] = reason
    return dict(sorted(chosen.items()))


def main():
    parser = argparse.ArgumentParser(description='挑选工步6画面用于笔头／笔尾点标注')
    parser.add_argument('--frames', type=Path, default=ROOT / 'outputs/paint_action_review_20261014_01/frames')
    parser.add_argument('--truth', type=Path,
                        default=ROOT / 'outputs/paint_action_review_20261014_01/reference/reviewed_events.csv')
    parser.add_argument('--interval', type=float, default=0.6)
    parser.add_argument('--output', type=Path, default=ROOT / '图像标注_笔头关键点')
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    files = {float(p.stem.split('_')[1]): p for p in args.frames.glob('frame_*.jpg')}
    if not files:
        parser.error('没有找到 frame_*.jpg')
    truth = read_events(args.truth)
    chosen = select(list(files), args.interval, FORCED)
    (args.output / '图片').mkdir(parents=True)
    (args.output / '标注').mkdir()
    with (args.output / 'selection.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['image', 'time_s', 'manual_action', 'reason', 'sha256'])
        for t, reason in chosen.items():
            source = files[t]
            shutil.copy2(source, args.output / '图片' / source.name)
            action = next((NAMES.get(e.label, str(e.label)) for e in truth if e.start_s <= t < e.end_s), '其他')
            writer.writerow([source.name, f'{t:.2f}', action, reason, hashlib.sha256(source.read_bytes()).hexdigest()])
    (args.output / '说明.md').write_text(GUIDE, encoding='utf-8', newline='\n')
    print(f'已挑选 {len(chosen)} 张：{(args.output / "图片").resolve()}')


if __name__ == '__main__':
    main()
