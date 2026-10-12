import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader, random_split
import pandas as pd
import numpy as np
import os
import glob
import sys

# 配置
SEQUENCE_LENGTH = 30
HIDDEN_SIZE = 64
NUM_LAYERS = 2
BATCH_SIZE = 32
EPOCHS = 50
DATA_DIR = 'data'
MODEL_PATH = 'sop_lstm.pth'

class HandDataset(Dataset):
    def __init__(self, sequences, labels):
        self.sequences = torch.FloatTensor(sequences)
        self.labels = torch.LongTensor(labels)
        
    def __len__(self):
        return len(self.sequences)
    
    def __getitem__(self, idx):
        return self.sequences[idx], self.labels[idx]

class LSTMModel(nn.Module):
    def __init__(self, input_size, hidden_size, num_layers, num_classes):
        super(LSTMModel, self).__init__()
        self.hidden_size = hidden_size
        self.num_layers = num_layers
        self.lstm = nn.LSTM(input_size, hidden_size, num_layers, batch_first=True)
        self.fc = nn.Linear(hidden_size, num_classes)
        
    def forward(self, x):
        # x shape: (batch, seq_len, input_size)
        # LSTM output shape: (batch, seq_len, hidden_size)
        out, _ = self.lstm(x)
        
        # 取最后一个时间步的输出
        out = out[:, -1, :]
        out = self.fc(out)
        return out

def load_data():
    files = glob.glob(os.path.join(DATA_DIR, "*.csv"))
    if not files:
        print("Error: data 目录下没有找到 CSV 文件。请先运行数据采集脚本。")
        return None, None

    all_sequences = []
    all_labels = []
    
    print(f"正在从 {len(files)} 个文件中加载数据...")
    
    for f in files:
        try:
            df = pd.read_csv(f)
            if len(df) < SEQUENCE_LENGTH:
                continue
            
            # 自动检测特征维度 (减去label列)
            feature_dim = df.shape[1] - 1
            if feature_dim != 126:
                print(f"警告: 文件 {f} 的特征维度为 {feature_dim}, 期望 126。跳过。")
                continue
                
            data = df.iloc[:, 1:].values # features (skip label col)
            labels = df.iloc[:, 0].values # labels
            
            # 滑动窗口生成序列
            for i in range(len(data) - SEQUENCE_LENGTH + 1):
                window_labels = labels[i : i+SEQUENCE_LENGTH]
                
                # 确保窗口内的数据属于同一个动作 (标签一致)
                if len(set(window_labels)) == 1:
                    all_sequences.append(data[i : i+SEQUENCE_LENGTH])
                    all_labels.append(window_labels[-1])
        except Exception as e:
            print(f"警告: 读取文件 {f} 失败: {e}")
            
    if not all_sequences:
        print("Error: 未能生成有效序列数据。请检查 CSV 文件内容。")
        return None, None
        
    return np.array(all_sequences), np.array(all_labels)

def train():
    # 1. 加载数据
    X, y = load_data()
    if X is None:
        return

    num_classes = int(max(y) + 1)
    print(f"检测到 {num_classes} 个类别, 总样本数: {len(X)}")

    # 2. 准备 Dataset 和 DataLoader
    dataset = HandDataset(X, y)
    
    # 划分训练集和测试集 (80/20)
    train_size = int(0.8 * len(dataset))
    test_size = len(dataset) - train_size
    train_dataset, test_dataset = random_split(dataset, [train_size, test_size])
    
    train_loader = DataLoader(train_dataset, batch_size=BATCH_SIZE, shuffle=True)
    test_loader = DataLoader(test_dataset, batch_size=BATCH_SIZE, shuffle=False)

    # 3. 初始化模型
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    print(f"使用设备: {device}")
    
    # Input size 改为 126
    model = LSTMModel(input_size=126, hidden_size=HIDDEN_SIZE, num_layers=NUM_LAYERS, num_classes=num_classes)
    
    # 增量训练支持
    if os.path.exists(MODEL_PATH):
        print(f"加载已有模型权重: {MODEL_PATH}")
        try:
            # 注意：如果类别数变了，加载可能会失败，这里简化处理，假设类别数不变或需手动处理
            state_dict = torch.load(MODEL_PATH, map_location=device)
            
            # 简单的权重形状检查
            if state_dict['fc.weight'].shape[0] == num_classes:
                model.load_state_dict(state_dict)
            else:
                print("警告: 现有模型类别数与当前数据不匹配，将重新开始训练。")
        except Exception as e:
            print(f"加载模型失败，将重新开始训练: {e}")

    model = model.to(device)

    # 4. 损失函数与优化器
    criterion = nn.CrossEntropyLoss()
    optimizer = optim.Adam(model.parameters(), lr=0.001)

    # 5. 训练循环
    best_acc = 0.0
    
    for epoch in range(EPOCHS):
        model.train()
        total_loss = 0
        
        for sequences, labels in train_loader:
            sequences = sequences.to(device)
            labels = labels.to(device)
            
            optimizer.zero_grad()
            outputs = model(sequences)
            loss = criterion(outputs, labels)
            loss.backward()
            optimizer.step()
            
            total_loss += loss.item()
            
        # 评估
        model.eval()
        correct = 0
        total = 0
        with torch.no_grad():
            for sequences, labels in test_loader:
                sequences = sequences.to(device)
                labels = labels.to(device)
                outputs = model(sequences)
                _, predicted = torch.max(outputs.data, 1)
                total += labels.size(0)
                correct += (predicted == labels).sum().item()
        
        acc = 100 * correct / total if total > 0 else 0
        print(f"Epoch [{epoch+1}/{EPOCHS}], Loss: {total_loss/len(train_loader):.4f}, Test Acc: {acc:.2f}%")
        
        # 保存最佳模型
        if acc >= best_acc:
            best_acc = acc
            torch.save(model.state_dict(), MODEL_PATH)
            # print("模型已保存")

    print(f"训练完成! 最佳准确率: {best_acc:.2f}%. 模型保存至: {MODEL_PATH}")

if __name__ == "__main__":
    train()
