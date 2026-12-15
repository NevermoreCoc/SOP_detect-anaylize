"""Jetson AGX Orin 工位端。

采集、推理与判定都在本机完成，断网照常运行。分组：core/（判定内核与识别）、
runtime/（取流、采样、轮切分）、station/（工位配置、下发、工单、模型转换）、
records/（轮记录与解释）、reporting/（向看板上报），以及 api.py（REST /
WebSocket / SSE / MJPEG 接口）、settings.py（运行参数）、main.py（应用装配）。

进程入口是仓库根目录的 serve.py，它转调 edge/main.py。
看板页面、人工复核与合规统计不在本仓库，由 PC / 看板端实现。
"""
import logging

# 作为库被导入时（测试、部署脚本）默认不往 stderr 打日志；服务进程由 edge/main.py
# 的 _configure_logging() 配根 logger，PC 下发的成功/失败反馈才会出现在 journalctl 里。
logging.getLogger('edge').addHandler(logging.NullHandler())
