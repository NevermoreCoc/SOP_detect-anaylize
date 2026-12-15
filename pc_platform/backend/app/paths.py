"""项目路径：后端根目录与常用子目录，所有模块统一从这里取路径。

ROOT 与 BACKEND 均指向 `pc_platform/backend/`，后端代码、配置和数据集中在这里；
服务启动命令在 `pc_platform/` 下执行 `python serve.py`。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT
DATA_DIR = ROOT / 'data'
OUTPUT_DIR = ROOT / 'outputs'
SOP_PATH = ROOT / 'config/sop.json'
