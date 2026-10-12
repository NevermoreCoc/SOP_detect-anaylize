import cv2
import mediapipe as mp
import math
import csv  # 引入csv库
import time

# ... (初始化代码同前) ...
mp_hands = mp.solutions.hands
hands = mp_hands.Hands(min_detection_confidence=0.5, min_tracking_confidence=0.5)

cap = cv2.VideoCapture(r'D:\sop_vibe\videos\input3.mp4')# 输入视频路径

# 1. 创建 CSV 文件写入器
csv_file = open('hand_data_analysis.csv', mode='w', newline='')
writer = csv.writer(csv_file)  
# 写入表头：帧号, 时间戳, 拇指食指距离
writer.writerow(['Frame', 'Timestamp', 'Pinch_Distance'])

frame_count = 0

while cap.isOpened():
    ret, frame = cap.read()
    if not ret:
        break
    
    frame_count += 1
    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    results = hands.process(rgb_frame)
    
    current_distance = 0.0 # 默认为0
    
    if results.multi_hand_landmarks:
        for hand_landmarks in results.multi_hand_landmarks:
            # 获取点4和点8
            p4 = hand_landmarks.landmark[4]
            p8 = hand_landmarks.landmark[8]
            
            # 计算欧式距离 (这里用归一化坐标即可，不用转像素，更通用)
            # 距离 = sqrt((x1-x2)^2 + (y1-y2)^2)
            dist = math.hypot(p4.x - p8.x, p4.y - p8.y)
            
            # 记录当前帧的距离
            current_distance = dist
            
            # 可视化：把距离数值写在头顶上，方便你肉眼核对
            h, w, c = frame.shape
            cx, cy = int(p8.x * w), int(p8.y * h)
            cv2.putText(frame, f"Dist: {dist:.4f}", (cx, cy - 20), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)

    # 2. 写入数据到 CSV
    writer.writerow([frame_count, time.time(), current_distance])

    cv2.imshow('Data Collection', frame)
    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

cap.release()
csv_file.close() # 记得关闭文件
cv2.destroyAllWindows()
print("数据已保存至 hand_data_analysis.csv，请用 Excel 打开分析波谷值。")