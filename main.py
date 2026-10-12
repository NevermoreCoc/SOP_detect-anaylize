import cv2
import mediapipe as mp
import os
import warnings
import sys

# 忽略警告
warnings.filterwarnings('ignore')
os.environ['TF_CPP_MIN_LOG_LEVEL'] = '2' 

# --- 1. 设置路径 (请确认路径中没有多余空格) ---
input_path = r'D:\sop_vibe\runs\detect\predict8\input2.avi'
output_path = 'output_skeleton1.avi' # 改用 .avi 兼容性更好

# --- 2. 检查输入文件 ---
if not os.path.exists(input_path):
    print(f"【致命错误】找不到文件: {input_path}")
    exit()

cap = cv2.VideoCapture(input_path)

# --- 3. 获取视频参数并打印调试信息 ---
fps = cap.get(cv2.CAP_PROP_FPS)
w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

print(f"视频加载成功！")
print(f"分辨率: {w}x{h}")
print(f"帧率: {fps}")

if w == 0 or h == 0:
    print("【致命错误】视频分辨率读取为0，可能是视频文件损坏或格式不支持。")
    exit()

# --- 4. 初始化写入器 (使用 XVID + AVI) ---
# 注意：写入的分辨率必须和每一帧图像的 shape 严格一致
fourcc = cv2.VideoWriter_fourcc(*'XVID')
out = cv2.VideoWriter(output_path, fourcc, fps, (w, h))

if not out.isOpened():
    print("【致命错误】视频写入器初始化失败！可能是编码器问题。")
    exit()

# --- MediaPipe 设置 ---
# 使用 utils.py 中的 HandProcessor 以保持一致性 (支持双手)
try:
    from utils import HandProcessor
    processor = HandProcessor(max_num_hands=2) # 显式指定双手
    use_custom_processor = True
except ImportError:
    # 如果没有 utils.py，回退到原生 MediaPipe
    mp_hands = mp.solutions.hands
    hands = mp_hands.Hands(min_detection_confidence=0.5, min_tracking_confidence=0.5, max_num_hands=2)
    mp_drawing = mp.solutions.drawing_utils
    use_custom_processor = False

frame_count = 0

while True:
    ret, frame = cap.read()
    if not ret:
        print(f"处理完成！共处理 {frame_count} 帧。")
        break

    frame_count += 1
    
    if use_custom_processor:
        results = processor.process_frame(frame)
        processor.draw_landmarks(frame, results)
    else:
        # 颜色转换 BGR -> RGB
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = hands.process(rgb_frame)

        # 绘制骨骼
        if results.multi_hand_landmarks:
            for hand_landmarks in results.multi_hand_landmarks:
                mp_drawing.draw_landmarks(frame, hand_landmarks, mp_hands.HAND_CONNECTIONS)

    # 打印进度
    if frame_count % 30 == 0:
        print(f"正在处理第 {frame_count} 帧...", end='\r')

    # 显示实时画面 
    # 使用 resizeWindow 确保显示窗口大小合适，而不是改变 frame 分辨率
    # 注意：cv2.imshow 不会改变 frame 数据，但如果之前的代码里有 resize 就会有问题
    # 这里我们只调整窗口显示大小，不调整 frame
    win_name = 'Hands Detection Demo'
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    
    # 首次调整窗口大小，避免每次循环都调
    if frame_count == 1:
        # 计算显示比例 (限制高度 800)
        display_h = min(h, 800)
        display_w = int(w * (display_h / h))
        cv2.resizeWindow(win_name, display_w, display_h)
        
    cv2.imshow(win_name, frame)
    
    # --- 关键：写入视频 (保持原始分辨率) ---
    out.write(frame)

    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

# --- 5. 释放资源 ---
cap.release()
out.release() # 这一步非常重要，不释放就是 0kb
cv2.destroyAllWindows()
print(f"视频已保存至: {os.path.abspath(output_path)}")