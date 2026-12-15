"""Orin 工位端进程入口（薄封装）。

被 systemd 或命令行调用，例如：

    python serve.py --host 0.0.0.0 --port 8780 --autostart station40

本文件只做转调：把控制权交给 edge/main.py 的 main()，由它解析命令行、装配 FastAPI
应用并起 uvicorn。接口、运行时、判定都在 edge/ 下，不在这里实现。
"""
from edge.main import main

if __name__ == '__main__':
    main()
