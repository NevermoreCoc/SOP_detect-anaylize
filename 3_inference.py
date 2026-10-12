"""Offline action recognition with traceable states and explicit SOP cycle bounds."""
import argparse
import csv
import math
from collections import deque
from datetime import datetime
from pathlib import Path

from prediction_events import to_events
from project_config import FEATURE_VERSION, MODEL_PATH, OUTPUT_DIR, SAMPLE_FPS, SEQUENCE_LENGTH, SOP_PATH, sample_due
from sop_analysis import analyze_cycle, load_config, write_events, write_report


def run(args):
    # Validate business definitions before interpreting numeric model labels.
    config = load_config(args.config)
    if (args.start is None) != (args.end is None):
        raise ValueError('生成 SOP 报告时 --start 和 --end 必须一起提供（原视频秒数）。')
    if args.start is not None and (not math.isfinite(args.start) or not math.isfinite(args.end)
                                  or args.start < 0 or args.end <= args.start):
        raise ValueError('一轮起止时间无效。')
    if not args.video.is_file():
        raise ValueError(f'找不到视频：{args.video}')
    if not args.model.is_file():
        raise ValueError('没有模型；请先准备独立视频标注并运行训练。')
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / 'predictions.csv').exists():
        raise ValueError('输出目录已有预测文件，请选择新的 --output 目录。')

    import cv2
    import torch
    from lstm_model import LSTMModel
    from utils import HandProcessor

    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    checkpoint = torch.load(args.model, map_location=device, weights_only=True)
    if (checkpoint.get('feature_version') != FEATURE_VERSION
            or checkpoint.get('sample_fps') != SAMPLE_FPS
            or checkpoint.get('sequence_length') != SEQUENCE_LENGTH):
        raise ValueError('模型缺少新格式元数据或特征版本不匹配，请重新训练，不沿用旧权重。')
    labels = checkpoint['labels']
    expected = sorted([config.get('idle_label', 0)] + [step['label'] for step in config['steps']])
    if labels != expected or checkpoint['label_names'] != {str(label): config['labels'][str(label)] for label in labels}:
        raise ValueError('当前动作定义与模型训练时不一致，请检查标签含义。')
    model = LSTMModel(hidden_size=checkpoint['hidden_size'], num_layers=checkpoint['num_layers'],
                      num_classes=len(labels)).to(device)
    model.load_state_dict(checkpoint['state_dict'])
    model.eval()
    source = str(args.video.resolve())
    cap = cv2.VideoCapture(source)
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or fps < SAMPLE_FPS - 1e-6 or total <= 0:
        cap.release()
        raise ValueError('视频无法读取，或帧率低于统一采样率 30 FPS。')
    duration = total / fps
    if args.end is not None and args.end > duration + 1e-6:
        cap.release()
        raise ValueError(f'一轮结束时间超过视频长度 {duration:.3f} 秒。')
    processor = HandProcessor()
    sequence = deque(maxlen=SEQUENCE_LENGTH)
    votes = deque(maxlen=3)
    predictions = []
    threshold = config.get('confidence_threshold', 0.7)
    interrupted = False
    actual_frames = 0
    try:
        for frame_idx in range(total):
            ok, frame = cap.read()
            if not ok:
                raise ValueError(f'视频读取在第 {frame_idx} 帧提前中断，未生成整轮报告。')
            actual_frames = frame_idx + 1
            results = processor.process_frame(frame)
            features = processor.extract_features(results)
            if features is None:
                sequence.clear()
                votes.clear()
            if not sample_due(frame_idx, fps):
                continue
            label, confidence = None, None
            status = 'no_hand'
            if features is not None:
                sequence.append(features)
                status = 'warming_up'
                if len(sequence) == SEQUENCE_LENGTH:
                    with torch.no_grad():
                        probabilities = model(torch.tensor([list(sequence)], dtype=torch.float32, device=device)).softmax(1)
                        score, index = probabilities.max(1)
                    votes.append((int(index.item()), float(score.item())))
                    status = 'unknown'
                    if len(votes) == 3 and len({vote[0] for vote in votes}) == 1 and min(vote[1] for vote in votes) >= threshold:
                        label = labels[votes[-1][0]]
                        confidence = min(vote[1] for vote in votes)
                        status = 'predicted'
            predictions.append({'frame_idx': frame_idx, 'timestamp_s': frame_idx / fps,
                                'label': label, 'confidence': confidence, 'status': status})
            if args.preview:
                processor.draw_landmarks(frame, results)
                display_text = f'Label {label} | {status} | {frame_idx/fps:.2f}s'
                cv2.putText(frame, display_text, (15, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
                scale = min(1, 1280 / frame.shape[1], 720 / frame.shape[0])
                cv2.imshow('SOP Video Analysis', cv2.resize(frame, None, fx=scale, fy=scale))
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    interrupted = True
                    break
            if frame_idx % max(1, int(fps * 5)) == 0:
                print(f'已处理 {frame_idx}/{total} 帧')
    finally:
        cap.release()
        processor.close()
        if args.preview:
            cv2.destroyAllWindows()
    with (args.output / 'predictions.csv').open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=['source_video', 'frame_idx', 'timestamp_s', 'label', 'confidence', 'status'])
        writer.writeheader()
        writer.writerows({'source_video': source, **row} for row in predictions)
    events = to_events(predictions, source, actual_frames / fps)
    write_events(args.output / 'events.csv', events)
    if args.start is not None and not interrupted:
        result = analyze_cycle(events, config, source, args.start, args.end)
        write_report(result, args.output)
        print(f'SOP 结果：{result["status"]}；报告：{args.output.resolve() / "report.md"}')
    elif interrupted:
        print('预览被中止，仅保存已处理部分的预测，未生成完整 SOP 报告。')
    else:
        print('已保存预测与动作片段；未指定单轮起止时间，因此未判断整轮是否合规。')


def main():
    parser = argparse.ArgumentParser(description='离线视频动作识别与单轮 SOP 检查')
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--model', type=Path, default=MODEL_PATH)
    parser.add_argument('--config', type=Path, default=SOP_PATH)
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--output', type=Path, default=OUTPUT_DIR / f'run_{datetime.now():%Y%m%d_%H%M%S_%f}')
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
