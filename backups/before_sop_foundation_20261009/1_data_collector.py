import cv2
import csv
import time
import os
import sys
import argparse
from utils import HandProcessor

# 默认配置
DEFAULT_VIDEO_PATH = r'D:\sop_vibe\videos\input2.mp4' # 如果没有命令行参数，尝试读取这个文件
DATA_DIR = 'data'
if not os.path.exists(DATA_DIR):
    os.makedirs(DATA_DIR)

class VideoAnnotator:
    def __init__(self, video_path, output_csv_path):
        self.video_path = video_path
        self.output_csv_path = output_csv_path
        
        self.cap = cv2.VideoCapture(video_path)
        if not self.cap.isOpened():
            raise ValueError(f"无法打开视频文件: {video_path}")
            
        self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        
        self.processor = HandProcessor()
        
        # 状态变量
        self.current_frame_idx = 0
        self.paused = True
        self.current_label = 0
        self.is_recording = True 
        self.is_auto_updating_trackbar = False # 防止 Trackbar 回调死循环

        # 存储标注数据: frame_idx -> [label, features]
        self.annotations = {}
        
        # UI 相关
        self.window_name = "Video Annotator"
        
        # 计算合适的窗口大小 (保持比例，最大高度 800)
        aspect_ratio = self.width / self.height
        display_height = min(self.height, 800)
        display_width = int(display_height * aspect_ratio)
        
        cv2.namedWindow(self.window_name, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(self.window_name, display_width, display_height)
        cv2.createTrackbar('Progress', self.window_name, 0, self.total_frames - 1, self.on_trackbar)

    def on_trackbar(self, val):
        if self.is_auto_updating_trackbar:
            return
            
        self.current_frame_idx = val
        self.cap.set(cv2.CAP_PROP_POS_FRAMES, val)
        # 拖动进度条时，暂停播放，方便定位
        self.paused = True 

    def save_data(self):
        """保存已标注的数据到 CSV"""
        if not self.annotations:
            print("没有数据可保存")
            return

        # 按帧顺序排序
        sorted_indices = sorted(self.annotations.keys())
        
        with open(self.output_csv_path, 'w', newline='') as f:
            writer = csv.writer(f)
            # 写入表头 (126 dims)
            header = ['label'] + [f'feat_{i}' for i in range(126)]
            writer.writerow(header)
            
            count = 0
            for idx in sorted_indices:
                label, features = self.annotations[idx]
                if features: # 确保有特征
                    row = [label] + features
                    writer.writerow(row)
                    count += 1
        
        print(f"已保存 {count} 帧数据到 {self.output_csv_path}")

    def run(self):
        print("开始标注...")
        print("操作指南:")
        print("  [Space] : 暂停/播放")
        print("  [0-9]   : 切换当前动作标签")
        print("  [A] / [D]: 上一帧 / 下一帧 (暂停时)")
        print("  [S]     : 保存 CSV")
        print("  [Esc]   : 退出")
        print(f"当前默认标签: {self.current_label}")

        # 增加防抖变量
        self.last_key_time = 0

        while True:
            # 1. 确保视频指针正确
            # 注意：如果只是播放，不需要每次 set，但为了支持 seek，我们需要保持同步
            # 为了性能，只有在 seek 后才 set，但 VideoCapture 的 read 会自动前进
            # 我们检查 cap 的 pos 是否与 current_frame_idx 一致
            # 这里简化逻辑：每次循环如果 paused，就 set；如果 playing，就 read 自动前进
            
            if self.paused:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, self.current_frame_idx)
                ret, frame = self.cap.read()
            else:
                # 播放模式
                if self.current_frame_idx >= self.total_frames:
                    self.paused = True
                    continue
                
                # 只需要 read，不需要 set，因为是连续读取
                # 但是如果刚刚从 seek 过来，可能需要注意。
                # 简单起见，利用 current_frame_idx 来控制
                # 如果发现不同步（比如被 trackbar 改了），则 set
                
                # 更稳健的方式：始终相信 read() 的顺序，除非 trackbar 发生变化
                # 但 trackbar 回调已经 set 了。
                # 唯一的问题是 read() 会增加 index。
                
                # 让我们简单处理：
                # 如果是播放状态，我们 read()，然后更新 current_frame_idx
                ret, frame = self.cap.read()
                if ret:
                    self.current_frame_idx = int(self.cap.get(cv2.CAP_PROP_POS_FRAMES)) - 1
            
            if not ret:
                # 读不到帧（比如到了末尾），暂停
                self.paused = True
                self.current_frame_idx = self.total_frames - 1
                continue

            # 2. 处理帧 (提取骨骼)
            # 为了标注，我们需要实时提取骨骼显示给用户看
            frame_disp = frame.copy()
            
            # 镜像 (可选，看原视频是否镜像) - 通常视频文件不需要镜像，除非是自拍录制
            # frame_disp = cv2.flip(frame_disp, 1) 
            
            results = self.processor.process_frame(frame_disp)
            features = self.processor.extract_features(results)
            self.processor.draw_landmarks(frame_disp, results)

            # 3. 自动记录 (如果是播放状态 或者 用户在暂停时明确想要记录?)
            # 逻辑：只要这一帧被“处理”过，且开启了 Recording，就用当前 Label 覆盖/添加
            # 为了防止 Seek 时误操作，我们只在 "Playing" 或者 "Step" 时记录，Seek 不记录
            # 但这里是在 While 循环里，难以区分是 Seek 还是 Play 导致的帧更新
            # 实际上，如果 paused，用户是在看某一帧。如果用户按了 '0'-'9'，应该更新这一帧的标签。
            
            # 策略：
            # - 如果 Playing: 自动将当前帧记为 current_label
            # - 如果 Paused: 只有当用户按下某些键时才更新？或者也自动更新？
            #   用户说“灵活切换帧的标注”。
            #   如果我暂停在第 100 帧，改成 Label 1，我希望第 100 帧变成 Label 1。
            #   所以我应该总是把当前显示的帧，记录为当前 Label。
            #   *除非* 用户想“只看不标”。但这是“数据采集器”，默认就是为了标数据。
            #   如果有 features，就记录。
            
            if features:
                self.annotations[self.current_frame_idx] = (self.current_label, features)
                status_color = (0, 255, 0) # Green
            else:
                # 没检测到手，也可以记录为 None 或者不记录
                # 暂时不记录
                status_color = (0, 0, 255) # Red

            # 4. 更新 Trackbar 显示 (防止循环调用)
            self.is_auto_updating_trackbar = True
            cv2.setTrackbarPos('Progress', self.window_name, self.current_frame_idx)
            self.is_auto_updating_trackbar = False

            # 5. UI 信息
            cv2.putText(frame_disp, f"Frame: {self.current_frame_idx}/{self.total_frames}", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
            cv2.putText(frame_disp, f"Label: {self.current_label}", (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 255), 3)
            cv2.putText(frame_disp, f"Mode: {'PAUSED' if self.paused else 'PLAYING'}", (20, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2)
            
            annotated_frames = len(self.annotations)
            cv2.putText(frame_disp, f"Saved Frames: {annotated_frames}", (20, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2)

            cv2.imshow(self.window_name, frame_disp)

            # 6. 按键处理
            # 始终使用较短的延时，保证 UI 响应流畅，同时避免 CPU 占用过高
            # 30ms 大约对应 33 FPS
            key = cv2.waitKey(30) & 0xFF

            if key == 27: # ESC
                break
            elif key == 32: # Space
                # 防抖逻辑：0.3秒内不响应重复按键
                current_time = time.time()
                if current_time - self.last_key_time > 0.3:
                    self.paused = not self.paused
                    self.last_key_time = current_time
            elif ord('0') <= key <= ord('9'):
                self.current_label = key - ord('0')
                # 立即更新当前暂停帧的标签 (如果暂停的话)
                if self.paused and features:
                     self.annotations[self.current_frame_idx] = (self.current_label, features)
            elif key == ord('s'):
                self.save_data()
            elif key == ord('a'): # Prev Frame
                if self.paused and self.current_frame_idx > 0:
                    self.current_frame_idx -= 1
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, self.current_frame_idx)
            elif key == ord('d'): # Next Frame
                if self.paused and self.current_frame_idx < self.total_frames - 1:
                    self.current_frame_idx += 1
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, self.current_frame_idx)

        # 退出前保存
        self.save_data()
        self.cap.release()
        cv2.destroyAllWindows()

def main():
    parser = argparse.ArgumentParser(description="视频动作标注工具")
    parser.add_argument("--video", type=str, default=DEFAULT_VIDEO_PATH, help="输入的视频文件路径")
    args = parser.parse_args()

    video_path = args.video
    if not os.path.exists(video_path):
        print(f"错误: 找不到文件 {video_path}")
        print(f"用法: python 1_data_collector.py --video <path_to_video>")
        # 如果是 IDE 环境，尝试询问或使用默认
        return

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    output_csv = os.path.join(DATA_DIR, f"annotation_{timestamp}.csv")

    annotator = VideoAnnotator(video_path, output_csv)
    annotator.run()

if __name__ == "__main__":
    main()
