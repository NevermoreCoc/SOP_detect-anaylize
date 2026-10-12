"""Video annotation with explicit edits and traceable frame timestamps."""
import argparse
import csv
import json
from datetime import datetime
from pathlib import Path

import cv2

from project_config import ANNOTATION_COLUMNS, DATA_DIR, FEATURE_COLUMNS, FEATURE_VERSION, SOP_PATH
from utils import HandProcessor

DEFAULT_VIDEO_PATH = r'D:\sop_vibe\videos\input2.mp4'


class VideoAnnotator:
    def __init__(self, video_path, output_csv_path):
        self.video_path = str(Path(video_path).resolve())
        self.output_csv_path = Path(output_csv_path)
        self.cap = cv2.VideoCapture(self.video_path)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if not self.cap.isOpened() or self.fps <= 0 or self.total_frames <= 0:
            self.cap.release()
            raise ValueError(f'无法读取视频或帧率无效: {video_path}')
        self.processor = HandProcessor()
        self.annotations = {}
        self.current_frame_idx = 0
        self.current_label = 0
        self.paused = True
        self.is_recording = True
        self.is_auto_updating_trackbar = False
        self.last_processed_idx = None
        self.window_name = 'Video Annotator'
        cv2.namedWindow(self.window_name, cv2.WINDOW_NORMAL)
        height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        display_h = min(height, 800)
        cv2.resizeWindow(self.window_name, int(width * display_h / height), display_h)
        cv2.createTrackbar('Progress', self.window_name, 0, self.total_frames - 1, self.on_trackbar)

    def on_trackbar(self, value):
        if not self.is_auto_updating_trackbar:
            self.current_frame_idx = value
            self.paused = True

    def record(self, features, metadata):
        row = {
            'source_video': self.video_path, 'frame_idx': self.current_frame_idx,
            'timestamp_s': self.current_frame_idx / self.fps, 'fps': self.fps,
            'label': self.current_label, 'feature_version': FEATURE_VERSION,
            **metadata,
        }
        row.update(zip(FEATURE_COLUMNS, features if features is not None else [0.0] * 126))
        self.annotations[self.current_frame_idx] = row

    def save_data(self):
        if not self.annotations:
            print('没有已标注帧可保存。')
            return
        self.output_csv_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.output_csv_path.with_suffix('.csv.tmp')
        with temporary.open('w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.DictWriter(handle, fieldnames=ANNOTATION_COLUMNS)
            writer.writeheader()
            writer.writerows(self.annotations[idx] for idx in sorted(self.annotations))
        temporary.replace(self.output_csv_path)
        print(f'已保存 {len(self.annotations)} 帧: {self.output_csv_path}')

    def run(self):
        print('空格=播放/暂停；数字=给当前帧标注；A/D=前后帧；R=开关录制；S=保存；Esc=退出')
        print('暂停浏览、拖动进度条不会覆盖标签。无手帧保存为 valid=0，训练时排除。')
        if SOP_PATH.exists():
            config = json.loads(SOP_PATH.read_text(encoding='utf-8-sig'))
            print('标签表:', config.get('labels', {}))
        cached = None
        try:
            while True:
                idx = self.current_frame_idx
                if cached is None or idx != self.last_processed_idx:
                    if self.last_processed_idx is not None and idx != self.last_processed_idx + 1:
                        self.processor.reset()
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ok, frame = self.cap.read()
                    if not ok:
                        raise ValueError(f'无法读取第 {idx} 帧')
                    results = self.processor.process_frame(frame)
                    features = self.processor.extract_features(results)
                    metadata = self.processor.detection_metadata(results)
                    self.processor.draw_landmarks(frame, results)
                    cached = (frame, features, metadata)
                    self.last_processed_idx = idx
                frame, features, metadata = cached
                if not self.paused and self.is_recording:
                    self.record(features, metadata)
                display = frame.copy()
                saved = self.annotations.get(idx)
                text = [
                    f'Frame {idx}/{self.total_frames-1} | Time {idx/self.fps:.2f}s',
                    f'Current label {self.current_label} | Saved label {saved["label"] if saved else "unmarked"}',
                    f'{"PAUSED" if self.paused else "PLAYING"} | Record {self.is_recording} | Hand valid {metadata["valid"]}',
                    f'Annotated frames {len(self.annotations)}',
                ]
                for line, value in enumerate(text):
                    cv2.putText(display, value, (15, 30 + line * 35), cv2.FONT_HERSHEY_SIMPLEX,
                                0.7, (0, 255, 255), 2)
                self.is_auto_updating_trackbar = True
                cv2.setTrackbarPos('Progress', self.window_name, idx)
                self.is_auto_updating_trackbar = False
                cv2.imshow(self.window_name, display)
                key = cv2.waitKey(30) & 0xFF
                if key == 27:
                    break
                if key == 32:
                    self.paused = not self.paused
                elif ord('0') <= key <= ord('9'):
                    self.current_label = key - ord('0')
                    self.record(features, metadata)
                elif key == ord('r'):
                    self.is_recording = not self.is_recording
                elif key == ord('s'):
                    self.save_data()
                elif self.paused and key in (ord('a'), ord('d')):
                    self.current_frame_idx = max(0, min(self.total_frames - 1, idx + (-1 if key == ord('a') else 1)))
                if not self.paused:
                    if self.current_frame_idx >= self.total_frames - 1:
                        self.paused = True
                    else:
                        self.current_frame_idx += 1
        finally:
            try:
                self.save_data()
            finally:
                self.cap.release()
                self.processor.close()
                cv2.destroyAllWindows()


def main():
    parser = argparse.ArgumentParser(description='保存带视频来源、时间和检测状态的动作标注')
    parser.add_argument('--video', default=DEFAULT_VIDEO_PATH)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not Path(args.video).is_file():
        parser.error(f'找不到视频: {args.video}')
    output = args.output or DATA_DIR / f'annotation_{datetime.now():%Y%m%d_%H%M%S_%f}.csv'
    if output.exists():
        parser.error(f'输出文件已存在，请换一个名称: {output}')
    VideoAnnotator(args.video, output).run()


if __name__ == '__main__':
    main()
