"""Shared paths and feature contract for the MediaPipe SOP pipeline."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "outputs"
MODEL_PATH = ROOT / "sop_lstm.pth"
SOP_PATH = ROOT / "config" / "sop.json"
FEATURE_VERSION = "mediapipe_wrist_relative_126_v1_unmirrored"
FEATURE_COLUMNS = [f"feat_{i}" for i in range(126)]
SAMPLE_FPS = 30.0
SEQUENCE_LENGTH = 30
ANNOTATION_COLUMNS = [
    "source_video", "frame_idx", "timestamp_s", "fps", "label",
    "valid", "left_present", "right_present", "feature_version",
    "left_wrist_x", "left_wrist_y", "right_wrist_x", "right_wrist_y",
] + FEATURE_COLUMNS


def sample_due(frame_idx, source_fps, target_fps=SAMPLE_FPS):
    """Select frames using video time, with the same rule in training/inference."""
    if source_fps < target_fps - 1e-6:
        raise ValueError(f"视频帧率 {source_fps:g} 低于统一采样率 {target_fps:g}，请单独处理。")
    return frame_idx == 0 or int(frame_idx * target_fps / source_fps + 1e-8) > int(
        (frame_idx - 1) * target_fps / source_fps + 1e-8
    )
