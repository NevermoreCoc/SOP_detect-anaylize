"""实时运行时。

live.py 串起取流 → 采样 → 识别 → 内核 → 轮记录／事件／控制指令；
video_source.py 提供海康 RTSP（GStreamer 硬解）与录像回放两种帧来源；
events.py 是进程内事件总线，供接口层订阅。

只负责把流程跑起来并分发结果，判定结论来自 edge/core/kernel.py，对外出口在 edge/api.py。
"""
