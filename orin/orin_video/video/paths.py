"""视频流服务项目内的路径常量。

ROOT 是 orin_video/ 目录，用来定位本项目的默认配置与部署脚本；
工位配置、录像登记与运行数据默认仍读取检测服务（orin_edge）的配置根，
由 serve.py 的 --edge-root 指定，不在这里写死。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
