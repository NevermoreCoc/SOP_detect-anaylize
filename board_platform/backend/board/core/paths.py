"""项目路径：ROOT 是 board_platform/，放 config/ 与 platform_data/。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = ROOT / 'platform_data'
