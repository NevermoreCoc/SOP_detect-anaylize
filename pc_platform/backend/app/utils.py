import os
import shutil
import tempfile
import hashlib

import cv2
import mediapipe as mp
import numpy as np

# --- MediaPipe Windows 中文路径 workaround ---
# MediaPipe 的 C++ 资源加载器在 Windows 上不认含非 ASCII（如中文）的路径。
# 当 venv/site-packages 里的 mediapipe 包路径含中文时，把 binarypb/tflite 等
# 资源文件复制到纯 ASCII 的临时目录，再 patch MediaPipe 的 resource 定位逻辑。
def _is_ascii(s):
    return all(ord(c) < 128 for c in str(s))

def _patch_mediapipe_paths():
    """在 Windows 且项目路径含非 ASCII 字符时 patch MediaPipe 资源加载。"""
    mp_dir = os.path.dirname(os.path.abspath(mp.__file__))
    if _is_ascii(mp_dir):
        return  # 纯 ASCII 路径不需要 patch

    ASCII_TMP = os.path.join(tempfile.gettempdir(), 'mp_resources_ascii')
    os.makedirs(ASCII_TMP, exist_ok=True)
    _copy_cache = {}

    def _copy_to_ascii(long_path):
        s = str(long_path)
        if _is_ascii(s):
            return long_path
        if s in _copy_cache:
            return _copy_cache[s]
        if not os.path.isfile(s):
            return long_path
        digest = hashlib.md5(s.encode('utf-8')).hexdigest()[:16]
        ext = os.path.splitext(s)[1]
        dest = os.path.join(ASCII_TMP, digest + ext)
        if not os.path.exists(dest) or os.path.getsize(dest) != os.path.getsize(s):
            shutil.copy2(s, dest)
        _copy_cache[s] = dest
        return dest

    from mediapipe.python._framework_bindings import validated_graph_config, resource_util

    # Patch 1: validated_graph.initialize — binarypb 路径
    _orig_init = validated_graph_config.ValidatedGraphConfig.initialize
    def _patched_init(self, binary_graph_path=None, graph_config=None):
        if binary_graph_path and os.path.isfile(str(binary_graph_path)):
            binary_graph_path = _copy_to_ascii(binary_graph_path)
        if graph_config is not None:
            return _orig_init(self, graph_config=graph_config)
        return _orig_init(self, binary_graph_path=binary_graph_path)
    validated_graph_config.ValidatedGraphConfig.initialize = _patched_init

    # Patch 2: resource_util.set_resource_dir — 把 mediapipe/modules 复制到 ASCII 位置
    _ASCII_SP = os.path.join(ASCII_TMP, 'site-packages_ascii')
    _orig_set_dir = resource_util.set_resource_dir

    def _patch_resource_dir(sp_dir):
        if _is_ascii(str(sp_dir)):
            return sp_dir
        target_modules = os.path.join(_ASCII_SP, 'mediapipe', 'modules')
        src_modules = os.path.join(str(sp_dir), 'mediapipe', 'modules')
        if os.path.isdir(src_modules):
            os.makedirs(target_modules, exist_ok=True)
            # 逐层补齐缺失或大小不一致的文件，避免旧缓存里只有空目录导致模型加载失败
            for root, _, files in os.walk(src_modules):
                rel = os.path.relpath(root, src_modules)
                dst_dir = target_modules if rel == '.' else os.path.join(target_modules, rel)
                os.makedirs(dst_dir, exist_ok=True)
                for name in files:
                    src_file = os.path.join(root, name)
                    dst_file = os.path.join(dst_dir, name)
                    if not os.path.exists(dst_file) or os.path.getsize(dst_file) != os.path.getsize(src_file):
                        shutil.copy2(src_file, dst_file)
            return _ASCII_SP
        return sp_dir

    def _patched_set_dir(path):
        return _orig_set_dir(_patch_resource_dir(path))
    resource_util.set_resource_dir = _patched_set_dir

_patch_mediapipe_paths()
# ---------------------------------------------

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
