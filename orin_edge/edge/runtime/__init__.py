"""实时运行时编排。

live.py 是实时运行时入口；station_runtime.py 负责单工位取流 → 采样 → 识别 → 判定 →
轮记录／事件／控制指令，tracker.py 做轮切分，preview.py 负责预览，manager.py 管理多工位；
events.py 是进程内事件总线，供接口层订阅；watchdog.py 负责服务看门狗。
取流实现在 edge.capture，识别在 edge.recognition，判定内核在 edge.judging.kernel。

只负责把流程跑起来并分发结果，对外出口在 edge/tools/api.py。
"""
