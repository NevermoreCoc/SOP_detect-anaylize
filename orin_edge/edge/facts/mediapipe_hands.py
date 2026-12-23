"""MediaPipe 手部检测的唯一实现：这里是本仓库唯一 import mediapipe 的地方。

职责：把一张 BGR 帧交给 MediaPipe 手部模型，返回与旧版 solutions 接口同形的结果，
并提供骨骼特征（相对手腕的 126 维）、手别元数据与绘制。
输入输出：输入是帧（BGR）与可选的手部模型路径；输出是带 multi_hand_landmarks／multi_handedness 的结果对象。
边界：只做检测与特征整理，不做任何工序判定；也不解析业务对象。
两种后端：优先用 Tasks API（用 .task 模型，按内存字节加载以兼容中文路径），
没有 Tasks 或模型文件缺失时退回旧版 solutions API。
"""
from pathlib import Path
from types import SimpleNamespace

import cv2
import mediapipe as mp
import numpy as np

from edge.tools.paths import ROOT


def _legacy_results(result):
    """把 MediaPipe Tasks 的输出适配成旧版 solutions 的结果形状。

    目的：上层（facts 记录、绘画）只认 multi_hand_landmarks／multi_handedness 这一套字段，
    这样新旧两种后端可以共用同一份后续代码。手别优先取 display_name，没有就用 category_name。
    返回：SimpleNamespace（含两个列表字段，未检测到时为空列表）。
    """
    handedness = []
    for categories in result.handedness:
        category = categories[0]
        handedness.append(SimpleNamespace(classification=[SimpleNamespace(
            label=category.display_name or category.category_name,
            score=category.score,
        )]))
    return SimpleNamespace(
        multi_hand_landmarks=[SimpleNamespace(landmark=landmarks) for landmarks in result.hand_landmarks],
        multi_handedness=handedness,
    )


class HandProcessor:
    """
    封装 MediaPipe 手部检测与骨骼特征提取逻辑

    构造参数：
        max_num_hands: 最多检测几只手。
        min_detection_confidence / min_tracking_confidence: 检测与跟踪的置信度门限（取值由调用方决定）。
        model_path: Tasks 后端用的 .task 手部模型路径；不给则用仓库内的默认位置。
    属性：有 Tasks API 且模型文件可用时走 Tasks 后端（self._tasks 为 True），否则走旧版 solutions。
    异常：显式给了 model_path 但文件不存在、或既无 Tasks 也无 solutions 可用时抛 ValueError。
    """
    def __init__(self, max_num_hands=2, min_detection_confidence=0.7, min_tracking_confidence=0.5,
                 model_path=None):
        explicit = model_path is not None
        model_path = Path(model_path) if explicit else ROOT / 'models/pt/mediapipe/hand_landmarker.task'
        try:
            from mediapipe.tasks.python import vision
        except Exception:   # 旧版 mediapipe 没有 Tasks API
            vision = None
        self._vision = None
        self._options = None
        self._timestamp_ms = 0
        if vision is not None and (model_path.is_file() or explicit):
            if not model_path.is_file():
                raise ValueError(f'找不到 MediaPipe 手部模型：{model_path}')
            self._tasks = True
            self._vision = vision
            # 用内存字节加载：Windows 上 MediaPipe 的 C++ 侧打不开含中文的路径
            self._options = vision.HandLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=model_path.read_bytes()),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=max_num_hands,
                min_hand_detection_confidence=min_detection_confidence,
                min_tracking_confidence=min_tracking_confidence,
            )
            self.hands = vision.HandLandmarker.create_from_options(self._options)
            self.mp_hands = None
            self.mp_drawing = None
            return
        if not hasattr(mp, 'solutions'):
            raise ValueError(f'找不到 MediaPipe 手部模型：{model_path}')
        self._tasks = False
        self.mp_hands = mp.solutions.hands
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

        frame: BGR 帧（视频流里就是这种格式）。
        返回：带 multi_hand_landmarks／multi_handedness 的结果对象。
        Tasks 后端按视频模式送入递增时间戳（当前按固定帧间隔累加），以保证跨帧跟踪连续。
        """
        # MediaPipe 需要 RGB 图像
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        if not self._tasks:
            return self.hands.process(frame_rgb)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
        self._timestamp_ms += 33
        return _legacy_results(self.hands.detect_for_video(image, self._timestamp_ms))

    def extract_features(self, results):
        """
        从检测结果中提取归一化的骨骼特征 (双手数)
        返回: 
            List[float]: 126维特征向量 (Left: 63 + Right: 63)
            如果没有检测到某只手，则填充 0；两只手都未检测到时返回 None
        说明: 特征按「相对手腕」的 x/y/z 偏移组织，因此与画面中的绝对位置无关。
        注意: 这里的 Left／Right 直接用 MediaPipe 的标签，未镜像视频上可能是反的，
              判定侧不要用左右标签做判断（见 facts/hands.py）。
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
        """把「有没有手」和手腕的绝对位置单独拿出来，与骨骼形状特征分开。

        返回：{'valid', 'left_present', 'right_present', 'left_wrist_x', 'left_wrist_y',
        'right_wrist_x', 'right_wrist_y'}；没有的那一侧位置留空字符串。
        """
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
        """跳到不相邻的帧时丢弃跟踪历史（Tasks 后端重建检测器，旧版直接 reset）。"""
        if self._tasks:
            self.hands.close()
            self.hands = self._vision.HandLandmarker.create_from_options(self._options)
            self._timestamp_ms = 0
        else:
            self.hands.reset()

    def close(self):
        """释放底层的 MediaPipe 检测器。"""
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
