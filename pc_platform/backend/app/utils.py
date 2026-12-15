import cv2
import mediapipe as mp
import numpy as np

class HandProcessor:
    """
    封装 MediaPipe 手部检测与骨骼特征提取逻辑
    """
    def __init__(self, max_num_hands=2, min_detection_confidence=0.7, min_tracking_confidence=0.5):
        self.mp_hands = mp.solutions.hands
        # 改为 max_num_hands=2
        self.hands = self.mp_hands.Hands(
            static_image_mode=False,
            max_num_hands=max_num_hands,
            min_detection_confidence=min_detection_confidence,
            min_tracking_confidence=min_tracking_confidence
        )
        self.mp_drawing = mp.solutions.drawing_utils

    def process_frame(self, frame):
        """
        处理单帧图像，返回 MediaPipe 的处理结果
        """
        # MediaPipe 需要 RGB 图像
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = self.hands.process(frame_rgb)
        return results

    def extract_features(self, results):
        """
        从检测结果中提取归一化的骨骼特征 (双手数)
        返回: 
            List[float]: 126维特征向量 (Left: 63 + Right: 63)
            如果没有检测到某只手，则填充 0；两只手都未检测到时返回 None
        """
        if not results.multi_hand_landmarks:
            return None

        # 初始化特征 (Left + Right)
        # 约定: 前63位是左手，后63位是右手
        features_dict = {'Left': [0.0]*63, 'Right': [0.0]*63}

        # 遍历检测到的手
        # multi_handedness 包含了标签 ('Left' 或 'Right')
        # 注意：MediaPipe 的 Left/Right 是相对于图像的，如果是镜像图像可能需要反转
        # 但这里我们主要依赖 MediaPipe 的输出标签
        
        for idx, hand_handedness in enumerate(results.multi_handedness):
            label = hand_handedness.classification[0].label # 'Left' or 'Right'
            
            # 获取对应的 landmarks
            if idx < len(results.multi_hand_landmarks):
                hand_landmarks = results.multi_hand_landmarks[idx]
                
                # 提取单手特征
                wrist = hand_landmarks.landmark[0]
                wrist_x, wrist_y, wrist_z = wrist.x, wrist.y, wrist.z
                
                single_hand_feats = []
                for landmark in hand_landmarks.landmark:
                    single_hand_feats.extend([
                        landmark.x - wrist_x,
                        landmark.y - wrist_y,
                        landmark.z - wrist_z
                    ])
                
                features_dict[label] = single_hand_feats

        # 合并 Left + Right
        return features_dict['Left'] + features_dict['Right']

    def detection_metadata(self, results):
        """Keep hand presence and absolute wrist position separate from pose features."""
        metadata = {
            'valid': int(bool(results.multi_hand_landmarks)),
            'left_present': 0, 'right_present': 0,
            'left_wrist_x': '', 'left_wrist_y': '',
            'right_wrist_x': '', 'right_wrist_y': '',
        }
        for landmarks, handedness in zip(
            results.multi_hand_landmarks or [], results.multi_handedness or []
        ):
            side = handedness.classification[0].label.lower()
            metadata[f'{side}_present'] = 1
            metadata[f'{side}_wrist_x'] = landmarks.landmark[0].x
            metadata[f'{side}_wrist_y'] = landmarks.landmark[0].y
        return metadata

    def reset(self):
        """Discard tracking history when seeking to a non-adjacent video frame."""
        self.hands.reset()

    def close(self):
        self.hands.close()

    def draw_landmarks(self, frame, results):
        """
        在图像上绘制手部骨骼
        """
        if results.multi_hand_landmarks:
            for hand_landmarks in results.multi_hand_landmarks:
                self.mp_drawing.draw_landmarks(
                    frame, 
                    hand_landmarks, 
                    self.mp_hands.HAND_CONNECTIONS
                )
