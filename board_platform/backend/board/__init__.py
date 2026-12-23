"""看板端服务：只显示 Orin 上报的结果，不判定、不出配置、不下发。

Directory layout (mirrors `orin_edge/edge/`):

    api.py              显示接口 `/api/board/...`
    storage.py          磁盘数据目录与 JSONL 读取
    core/               项目路径、已发布配置读取
    records/            轮记录与统计
    reporting/          Orin 上报接收、事件扇出
    station/            工位配置读取

判定只在 Orin 的 `edge/judging/kernel.py`，这里读到什么就显示什么。
"""
