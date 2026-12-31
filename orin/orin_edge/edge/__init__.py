"""Jetson AGX Orin 工位端。

采集、推理与判定都在本机完成，断网照常运行。按处理流程分组：
capture/（相机取流）→ facts/（提取画面事实）→ recognition/（识别）→ judging/（判定）→
records/（生成轮记录）→ reporting/（上报看板和 PC），另有 runtime/（实时运行时编排）、
station/（工位配置、下发、工单、模型转换）、tools/（共享路径/配置读取、存储、接口与工具脚本），
以及 main.py（应用装配）；REST / WebSocket / SSE / MJPEG 接口、运行参数与数据读写在 edge/tools/ 下。

进程入口是仓库根目录的 serve.py，它转调 edge/main.py。
看板页面、人工复核与合规统计不在本仓库，由 PC / 看板端实现。
"""
import logging

# 作为库被导入时（测试、部署脚本）默认不往 stderr 打日志；服务进程由 edge/main.py
# 的 _configure_logging() 配根 logger，PC 下发的成功/失败反馈才会出现在 journalctl 里。
logging.getLogger('edge').addHandler(logging.NullHandler())
