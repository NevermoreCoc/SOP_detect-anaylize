"""取帧层。

video_source.py 提供两种帧来源：相机画面来自视频流服务（../orin_video，ServiceSource），
录像回放直接读文件（FileSource）。相机驱动与录像已移到视频流服务项目，本服务不再打开相机。

只负责取帧与时序，不做画面事实提取、识别或判定。
"""
