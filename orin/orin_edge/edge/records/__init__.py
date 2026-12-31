"""轮记录层。

cycles.py 读写 platform_data/ 下的轮记录与部署登记；judging.py 与 explain.py 把内核
结果组织成可落盘、可上报的结构；view.py 按播放时间展开内核判定；videos.py 读取已登记录像。

只负责记录的结构与存取，不放判定逻辑、也不做统计；合规率、复核与统计口径在 PC/看板侧。
"""
