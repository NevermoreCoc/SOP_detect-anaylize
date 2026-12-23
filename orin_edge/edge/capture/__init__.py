"""相机取流层。

video_source.py 提供海康 RTSP（GStreamer 硬解）、MVS 工业相机、USB 相机与录像回放帧来源；
mvs_camera.py 是海康 MVS SDK 封装；recorder.py 在实时识别时同步录像并记录逐帧时间。

只负责取流与录像，不做画面事实提取、识别或判定。
"""
