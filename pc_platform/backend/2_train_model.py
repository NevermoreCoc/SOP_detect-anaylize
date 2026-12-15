"""Train on traceable annotations with a genuinely separate validation video."""
import argparse
import json
from collections import Counter
from pathlib import Path

from app.dataset.annotation_data import audit_data, collect_sequences, load_groups, split_by_video
from app.project_config import DATA_DIR, FEATURE_COLUMNS, MODEL_PATH, OUTPUT_DIR, SAMPLE_FPS, SEQUENCE_LENGTH, SOP_PATH
from app.video.regions import load_regions, model_feature_version, region_feature_names, region_features
from app.analysis.sop_analysis import load_config


def train(args):
    audit_data(args.data_dir, args.output)
    if args.audit_only:
        print(f'数据检查已保存：{args.output.resolve() / "data_audit.md"}')
        return
    config = load_config(args.config)
    regions = []
    if args.regions:
        regions = load_regions(args.regions)['regions']
        if not regions:
            raise ValueError('--regions 指定的文件没有任何区域。')
    extra = (lambda row: region_features(row, regions)) if regions else None
    input_size = len(FEATURE_COLUMNS) + len(region_feature_names(regions))
    if not args.validation_video:
        raise ValueError('请用 --validation-video 指定独立验证视频；不再随机拆分重叠窗口。')
    groups, notes = load_groups(args.data_dir)
    for note in notes:
        print(note)
    if not groups:
        raise ValueError('目前没有可追溯的新格式标注。请先确认动作定义并重新标注，旧 CSV 不自动推测时间。')
    train_groups, validation_groups = split_by_video(groups, args.validation_video)
    train_x, train_y = collect_sequences(train_groups, extra)
    validation_x, validation_y = collect_sequences(validation_groups, extra)
    if not train_y or not validation_y:
        raise ValueError('训练和验证都需要连续至少 30 个有效采样帧、同一标签的窗口。')
    labels = sorted([config.get('idle_label', 0)] + [step['label'] for step in config['steps']])
    allowed = set(labels)
    if (set(train_y) | set(validation_y)) - allowed:
        raise ValueError('标注含有 SOP 配置未定义的标签。')
    for name, targets in [('训练', train_y), ('验证', validation_y)]:
        if allowed - set(targets):
            raise ValueError(f'{name}视频缺少标签 {sorted(allowed - set(targets))} 的有效窗口，请补充独立操作样本。')
    if args.model.exists() and not args.overwrite:
        raise ValueError(f'模型已存在：{args.model}。保留它或用 --overwrite 明确覆盖。')
    if args.epochs <= 0 or args.batch_size <= 0:
        raise ValueError('epochs 和 batch-size 必须大于零。')

    import torch
    from torch import nn
    from torch.utils.data import DataLoader, TensorDataset
    from app.training.lstm_model import LSTMModel

    torch.manual_seed(args.seed)
    label_to_index = {label: idx for idx, label in enumerate(labels)}
    train_data = TensorDataset(torch.tensor(train_x, dtype=torch.float32),
                               torch.tensor([label_to_index[label] for label in train_y]))
    validation_data = TensorDataset(torch.tensor(validation_x, dtype=torch.float32),
                                    torch.tensor([label_to_index[label] for label in validation_y]))
    train_loader = DataLoader(train_data, batch_size=args.batch_size, shuffle=True)
    validation_loader = DataLoader(validation_data, batch_size=args.batch_size)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    model = LSTMModel(input_size=input_size, num_classes=len(labels)).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
    criterion = nn.CrossEntropyLoss()
    best_accuracy = -1
    history = []
    args.model.parent.mkdir(parents=True, exist_ok=True)
    for epoch in range(args.epochs):
        model.train()
        loss_sum = 0
        for features, targets in train_loader:
            optimizer.zero_grad()
            output = model(features.to(device))
            loss = criterion(output, targets.to(device))
            loss.backward()
            optimizer.step()
            loss_sum += loss.item()
        model.eval()
        correct = 0
        matrix = [[0] * len(labels) for _ in labels]
        with torch.no_grad():
            for features, targets in validation_loader:
                predicted = model(features.to(device)).argmax(1).cpu()
                correct += (predicted == targets).sum().item()
                for actual, prediction in zip(targets.tolist(), predicted.tolist()):
                    matrix[actual][prediction] += 1
        accuracy = correct / len(validation_data)
        metrics = {'epoch': epoch + 1, 'loss': loss_sum / len(train_loader), 'validation_accuracy': accuracy}
        history.append(metrics)
        print(f'Epoch {epoch+1}/{args.epochs}: loss={metrics["loss"]:.4f}, validation={accuracy:.2%}')
        if accuracy > best_accuracy:
            best_accuracy = accuracy
            checkpoint = {
                'state_dict': model.state_dict(), 'labels': labels,
                'label_names': {str(label): config['labels'][str(label)] for label in labels},
                'feature_version': model_feature_version(regions), 'input_size': input_size,
                'regions': regions, 'sample_fps': SAMPLE_FPS,
                'sequence_length': SEQUENCE_LENGTH, 'hidden_size': 64, 'num_layers': 2,
                'train_videos': sorted(train_groups), 'validation_videos': sorted(validation_groups),
                'best_epoch': epoch + 1, 'validation_accuracy': accuracy,
            }
            temporary = args.model.with_suffix('.pth.tmp')
            torch.save(checkpoint, temporary)
            temporary.replace(args.model)
            report = {
                'best_epoch': epoch + 1, 'validation_accuracy': accuracy, 'labels': labels,
                'confusion_matrix_rows_actual_columns_predicted': matrix,
                'per_class': {str(label): {
                    'support': sum(matrix[idx]),
                    'recall': matrix[idx][idx] / sum(matrix[idx]) if sum(matrix[idx]) else None,
                } for idx, label in enumerate(labels)},
                'train_windows': len(train_y), 'validation_windows': len(validation_y),
                'train_label_counts': dict(Counter(train_y)), 'validation_label_counts': dict(Counter(validation_y)),
                'train_videos': sorted(train_groups), 'validation_videos': sorted(validation_groups),
                'note': '验证集用于选模型，不能当作独立最终测试结果。还需未用于选模型的完整正常及异常操作视频验收。',
            }
            (args.output / 'validation_metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    (args.output / 'training_history.json').write_text(json.dumps(history, indent=2), encoding='utf-8')
    print(f'模型：{args.model.resolve()}；最佳验证准确率：{best_accuracy:.2%}（不是最终验收准确率）')


def main():
    parser = argparse.ArgumentParser(description='按视频分组训练 SOP LSTM')
    parser.add_argument('--data-dir', type=Path, default=DATA_DIR)
    parser.add_argument('--config', type=Path, default=SOP_PATH)
    parser.add_argument('--validation-video', action='append', help='新标注中独立验证视频的原始路径，可重复传入')
    parser.add_argument('--regions', type=Path, help='可选：拼接手腕区域特征（如 config/regions.json，需已确认）')
    parser.add_argument('--model', type=Path, default=MODEL_PATH)
    parser.add_argument('--output', type=Path, default=OUTPUT_DIR / 'training')
    parser.add_argument('--epochs', type=int, default=50)
    parser.add_argument('--batch-size', type=int, default=32)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--audit-only', action='store_true')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args()
    try:
        train(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
