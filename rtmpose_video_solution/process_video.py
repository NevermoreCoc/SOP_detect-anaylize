import cv2
import numpy as np
import argparse
import time
import os
import sys

# 确保 OpenMMLab 库可用
try:
    from mmpose.apis import MMPoseInferencer
    from mmengine.structures import InstanceData
except ImportError:
    print("错误：未找到 OpenMMLab 库。请先激活虚拟环境并运行 setup_env.bat。")
    sys.exit(1)

def parse_args():
    parser = argparse.ArgumentParser(description='RTMPose 视频处理器')
    parser.add_argument('--input', type=str, default=r'D:\sop_vibe\videos\input2.mp4', help='输入视频文件的路径')
    parser.add_argument('--output', type=str, default='output_rtmpose.mp4', help='输出视频文件的路径')
    parser.add_argument('--device', type=str, default=None, help='用于推理的设备 (例如: cuda:0 或 cpu)')
    parser.add_argument('--vis-thr', type=float, default=0.3, help='可视化置信度阈值')
    return parser.parse_args()

def normalize_wrist_relative(keypoints):
    """
    对手部关键点执行相对于手腕的归一化。
    参数:
        keypoints (np.ndarray): 形状为 (21, 2) 或 (21, 3)
    返回:
        normalized_flat (np.ndarray): 形状为 (63,) 的归一化特征向量
    """
    if keypoints is None or len(keypoints) == 0:
        return np.zeros(63, dtype=np.float32)

    # 如果尚未转换为 numpy 数组，则进行转换
    kp = np.array(keypoints, dtype=np.float32)

    # 确保形状为 (21, 2) 或 (21, 3)
    if kp.shape[0] != 21:
        return np.zeros(63, dtype=np.float32)

    # 提取手腕坐标 (索引 0)
    wrist = kp[0, :2]

    # 所有点减去手腕坐标 (仅 x, y)
    kp[:, :2] -= wrist

    # 如果输入是 2D (x, y)，则用 z=0 填充使其变为 3D
    if kp.shape[1] == 2:
        z = np.zeros((21, 1), dtype=np.float32)
        kp = np.hstack((kp, z))
    elif kp.shape[1] == 3:
        # 如果输入是 3D，确保 z 为 0 (因为 RTMPose 2D 在没有 lifting 的情况下无法准确预测深度)
        # 但是，为了符合“修补 Z 轴 (设为 0)”的要求，我们将 Z 设为 0。
        kp[:, 2] = 0.0

    # 展平为 63 维向量
    return kp.flatten()

def draw_hand_skeleton(img, keypoints, score, thr=0.3):
    """
    在图像上绘制手部骨架。
    参数:
        img: 图像帧
        keypoints: 形状 (21, 2)
        score: 置信度分数
        thr: 阈值
    """
    if score < thr:
        return img

    # 手部连接 (MediaPipe/COCO-Hand 风格)
    # 0: 手腕
    # 1-4: 拇指
    # 5-8: 食指
    # 9-12: 中指
    # 13-16: 无名指
    # 17-20: 小指
    connections = [
        (0, 1), (1, 2), (2, 3), (3, 4),       # 拇指
        (0, 5), (5, 6), (6, 7), (7, 8),       # 食指
        (0, 9), (9, 10), (10, 11), (11, 12),  # 中指
        (0, 13), (13, 14), (14, 15), (15, 16),# 无名指
        (0, 17), (17, 18), (18, 19), (19, 20) # 小指
    ]

    # 颜色 (BGR)
    color_bone = (0, 255, 0)
    color_joint = (0, 0, 255)

    kp = keypoints.astype(int)

    # 绘制连接
    for p1, p2 in connections:
        if p1 < len(kp) and p2 < len(kp):
            cv2.line(img, tuple(kp[p1]), tuple(kp[p2]), color_bone, 2)

    # 绘制关节
    for i, point in enumerate(kp):
        cv2.circle(img, tuple(point), 3, color_joint, -1)
        # 可选: 标记手腕
        if i == 0:
            cv2.putText(img, "Wrist", tuple(point), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)

    return img

def main():
    args = parse_args()

    # 检查输入文件
    if not os.path.exists(args.input):
        print(f"错误: 未找到输入视频文件 '{args.input}'。")
        sys.exit(1)

    print(f"正在初始化 MMPoseInferencer 用于手部检测...")
    try:
        # 初始化推理器
        # pose2d='hand' 会自动下载 RTMPose-m 或类似模型
        # 如果未指定 device，将自动选择
        inferencer = MMPoseInferencer(pose2d='hand', device=args.device)
    except Exception as e:
        print(f"初始化 MMPoseInferencer 失败: {e}")
        sys.exit(1)

    # 打开视频
    cap = cv2.VideoCapture(args.input)
    if not cap.isOpened():
        print(f"错误: 无法打开视频 '{args.input}'")
        sys.exit(1)

    # 获取视频属性
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    # 初始化视频写入器
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    out = cv2.VideoWriter(args.output, fourcc, fps, (width, height))

    print(f"正在处理视频: {args.input} ({width}x{height}, {fps} FPS, {total_frames} 帧)")
    print(f"保存输出至: {args.output}")

    frame_idx = 0
    start_time = time.time()

    while cap.isOpened():
        ret, frame = cap.read()
        if not ret:
            break

        frame_idx += 1
        loop_start = time.time()

        # 推理
        # return_vis=False 因为我们要手动绘制并提取特征
        result_generator = inferencer(frame, return_vis=False)
        result = next(result_generator) # 获取结果字典

        # 提取第一帧（当前帧）的实例列表
        frame_predictions = result.get('predictions', [[]])[0]
        
        detected_hands = 0
        
        for inst in frame_predictions:
            # MMPose 1.x 默认返回字典格式的实例数据
            if not isinstance(inst, dict) or 'keypoints' not in inst:
                continue
                
            keypoints = np.array(inst['keypoints'])
            scores = np.array(inst['keypoint_scores'])
                
            # 确保 keypoints 和 scores 是 numpy 数组
            # 确保形状为 (21, 2)，如果有额外维度则移除
            keypoints = np.array(keypoints)
            if keypoints.ndim > 2:
                keypoints = keypoints.squeeze()
            
            scores = np.array(scores)
            if scores.ndim > 1:
                scores = scores.squeeze()

            # 检查平均分数以过滤错误检测
            avg_score = np.mean(scores)
            
            # 低置信度调试打印
            if avg_score < args.vis_thr:
                # print(f"跳过低分数的检测: {avg_score:.2f}")
                continue

            detected_hands += 1

            # 1. 相对于手腕的归一化和填充
            normalized_features = normalize_wrist_relative(keypoints)
            
            # (可选) 如果需要，可以在此处将 `normalized_features` 保存到 CSV
            # 目前，我们只打印前几个值到控制台进行验证
            if frame_idx % 30 == 0 and detected_hands == 1:
                print(f"帧 {frame_idx}: 手部特征 [0:3]: {normalized_features[0:3]}")

            # 2. 绘制可视化
            draw_hand_skeleton(frame, keypoints, avg_score, args.vis_thr)

        # 计算 FPS
        process_time = time.time() - loop_start
        current_fps = 1.0 / process_time if process_time > 0 else 0.0

        # 绘制状态
        status_color = (0, 255, 0) if detected_hands > 0 else (0, 0, 255)
        status_text = f"Hands Detected: {detected_hands}"
        cv2.putText(frame, status_text, (10, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.0, status_color, 2)

        # 在帧上绘制 FPS
        cv2.putText(frame, f"FPS: {current_fps:.1f} | Frame: {frame_idx}/{total_frames}", 
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        
        # 写入帧
        out.write(frame)

        # 显示预览
        # 如果帧太大，调整大小以便更好地查看
        display_frame = frame
        if width > 1280 or height > 720:
            scale = min(1280/width, 720/height)
            display_frame = cv2.resize(frame, (int(width*scale), int(height*scale)))
            
        cv2.imshow('RTMPose Preview', display_frame)
        
        # 按 'q' 退出
        if cv2.waitKey(1) & 0xFF == ord('q'):
            print("用户中断。")
            break

        if frame_idx % 50 == 0:
            print(f"已处理 {frame_idx}/{total_frames} 帧. (FPS: {current_fps:.1f})")

    # 清理
    cap.release()
    out.release()
    cv2.destroyAllWindows()
    
    total_time = time.time() - start_time
    print(f"\n完成！在 {total_time:.2f} 秒内处理了 {frame_idx} 帧。")
    print(f"输出已保存至 {args.output}")

if __name__ == '__main__':
    main()
