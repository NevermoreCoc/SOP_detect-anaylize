import cv2
import torch
import torch.nn as nn
import numpy as np
import os
from collections import deque
import torch.nn.functional as F
from utils import HandProcessor

# 重新定义模型结构 (需与训练脚本一致)
class LSTMModel(nn.Module):
    def __init__(self, input_size, hidden_size, num_layers, num_classes):
        super(LSTMModel, self).__init__()
        self.lstm = nn.LSTM(input_size, hidden_size, num_layers, batch_first=True)
        self.fc = nn.Linear(hidden_size, num_classes)
        
    def forward(self, x):
        out, _ = self.lstm(x)
        out = out[:, -1, :]
        out = self.fc(out)
        return out

def main():
    MODEL_PATH = 'sop_lstm.pth'
    if not os.path.exists(MODEL_PATH):
        print(f"Error: 模型文件 {MODEL_PATH} 不存在。请先运行 2_train_model.py。")
        return

    # 1. 加载模型
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    print(f"使用设备: {device}")

    try:
        state_dict = torch.load(MODEL_PATH, map_location=device)
        # 从权重中推断类别数
        num_classes = state_dict['fc.weight'].shape[0]
        print(f"检测到模型类别数: {num_classes}")
        
        model = LSTMModel(input_size=126, hidden_size=64, num_layers=2, num_classes=num_classes)
        model.load_state_dict(state_dict)
        model.to(device)
        model.eval()
    except Exception as e:
        print(f"模型加载失败: {e}")
        return

    # 定义动作标签映射 (您可以根据实际训练的动作修改这里)
    # 假设 0 是背景/空闲
    action_map = {0: "Idle/Background"}
    for i in range(1, num_classes):
        action_map[i] = f"Action {i}"

    # 2. 初始化推理相关变量
    sequence_length = 30
    sequence_buffer = deque(maxlen=sequence_length)
    
    # 平滑处理缓冲区: 存储最近3帧的 (prediction, confidence)
    prediction_buffer = deque(maxlen=3)
    
    current_action = "Waiting..."
    current_conf = 0.0

    # 3. 启动摄像头
    cap = cv2.VideoCapture(0)
    processor = HandProcessor()
    
    print("开始实时推理... 按 'q' 退出")

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
                
            frame = cv2.flip(frame, 1)
            
            # 处理
            results = processor.process_frame(frame)
            features = processor.extract_features(results)
            processor.draw_landmarks(frame, results)

            if features is not None:
                sequence_buffer.append(features)
                
                if len(sequence_buffer) == sequence_length:
                    # 转换为 Tensor
                    input_tensor = torch.FloatTensor([list(sequence_buffer)]).to(device)
                    
                    with torch.no_grad():
                        output = model(input_tensor)
                        probabilities = F.softmax(output, dim=1)
                        conf, predicted = torch.max(probabilities, 1)
                        
                        pred_idx = predicted.item()
                        conf_val = conf.item()
                        
                        prediction_buffer.append((pred_idx, conf_val))
                        
                        # 平滑逻辑: 连续 3 帧一致且置信度 > 0.7
                        if len(prediction_buffer) == 3:
                            p1, c1 = prediction_buffer[0]
                            p2, c2 = prediction_buffer[1]
                            p3, c3 = prediction_buffer[2]
                            
                            if p1 == p2 == p3 and c3 > 0.7:
                                current_action = action_map.get(p1, f"Unknown-{p1}")
                                current_conf = c3
            else:
                # 如果丢失手部跟踪，可以选择清空缓冲区或者保持状态
                # 这里选择清空，以免拼接不连续的动作
                if len(sequence_buffer) > 0:
                    sequence_buffer.clear()
                    prediction_buffer.clear()
                    # current_action = "No Hand" # 可选：立即显示无手

            # 4. 可视化
            # 绘制背景框
            cv2.rectangle(frame, (0, 0), (640, 60), (245, 117, 16), -1)
            
            # 显示动作名称
            cv2.putText(frame, 'ACTION', (15, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
            cv2.putText(frame, current_action, (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2, cv2.LINE_AA)
            
            # 显示置信度
            cv2.putText(frame, 'CONFIDENCE', (400, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
            cv2.putText(frame, f"{current_conf:.2f}", (400, 50), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2, cv2.LINE_AA)

            cv2.imshow('SOP Action Recognition', frame)
            
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
                
    finally:
        cap.release()
        cv2.destroyAllWindows()

if __name__ == "__main__":
    main()
