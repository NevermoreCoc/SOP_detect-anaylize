"""Train a small YOLO11n box detector from local weights.

Inference is intentionally not provided on PC; it belongs to Orin.
"""
import argparse
import json
from pathlib import Path

import app.video.progress
from app.paths import ROOT

DETECTION_WEIGHTS = ROOT / 'outputs/detector_assets/yolo11n.pt'


def train(data, output, epochs, imgsz):
    from ultralytics import YOLO
    model = YOLO(str(DETECTION_WEIGHTS))
    app.video.progress.attach_training(model, epochs)
    # ultralytics 8.4 nests a relative project under runs/, so pass an absolute path.
    model.train(data=str(data), epochs=epochs, imgsz=imgsz, device='cpu', project=str(Path(output).resolve()),
                name='fit', exist_ok=False, deterministic=True, amp=False, plots=False, val=True, verbose=False)
    separate_val = 'val: images/val' in Path(data).read_text(encoding='utf-8')
    note = {'weights': str(output / 'fit/weights/last.pt'), 'epochs': epochs, 'imgsz': imgsz, 'data': str(data),
            'independent_accuracy': None,
            'validation_role': 'same_recording_time_block' if separate_val else 'training_replay_only'}
    (output / 'training.json').write_text(json.dumps(note, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return output / 'fit/weights/last.pt'


def main():
    parser = argparse.ArgumentParser(description='训练小型 YOLO11n 框检测器；推理只在 Orin 执行')
    parser.add_argument('command', choices=['train'])
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--epochs', type=int, default=80)
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and (args.output.is_file() or any(args.output.iterdir())):
        parser.error('输出已存在')
    args.output.mkdir(parents=True)
    print(f'权重：{train(args.data, args.output, args.epochs, args.imgsz)}')


if __name__ == '__main__':
    main()
