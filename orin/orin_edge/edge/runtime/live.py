"""实时运行时总入口。

职责与位置：edge.main 装配 LiveManager，LiveManager 为每个工位建一个 StationRuntime；
StationRuntime 起取流、采样判定、预览三种线程，调 CycleTracker 做轮切分与判定，把结果
落成轮记录、关键帧与事件，经 EventHub 分发给本机 SSE / WebSocket 与看板上报。
边界：不含识别算法与判定规则——识别只走 edge.recognition.engine，判定只走
edge.judging.kernel（经 edge.records.judging）；本模块只管时序、线程、控制指令与落盘，
不另写第二套判定，也不做合规统计（统计在 PC / 看板侧）。

拆分后的模块：
- tracker.py：recognition_observer 与 CycleTracker 轮切分；
- preview.py：预览绘制与 PreviewWorker；
- station_runtime.py：StationRuntime 单工位运行时；
- manager.py：LiveManager 工位管理器。
本文件保留对外导出，原有 import 用法不变。
"""
from edge.runtime.events import EventHub
from edge.runtime.manager import LiveManager
from edge.runtime.preview import (FONT_PATHS, ROTATIONS, PreviewWorker, draw_preview, label_font, labelled_boxes,
                                  rotate_preview, small_jpeg)
from edge.runtime.station_runtime import StationRuntime
from edge.runtime.tracker import EPS, CycleTracker, recognition_observer

__all__ = [
    'EPS', 'FONT_PATHS', 'ROTATIONS', 'CycleTracker', 'EventHub', 'LiveManager', 'PreviewWorker', 'StationRuntime',
    'draw_preview', 'label_font', 'labelled_boxes', 'recognition_observer', 'rotate_preview', 'small_jpeg',
]
