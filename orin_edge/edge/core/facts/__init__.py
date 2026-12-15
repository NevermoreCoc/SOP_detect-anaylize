"""画面事实层：把一个采样帧里的检测框、手部关键点、笔头关键点变成可存可读的记录。

职责：承载“模型看到什么”这一步——模型加载与推理、手部几何、笔关键点与检测框后处理。
输入输出：输入是帧图像与工位绑定里的模型登记；输出是 facts 记录（平台线格式的 dict），
供 edge.core.recognition 逐帧取用。
边界：只产出事实，不做任何工序判定（判定只在 edge.core.kernel）；也不决定跑哪些模型——
模型清单由工位绑定给出。
导入约定：本包内 hands.py、pen.py、postprocess.py 是纯几何／纯数据，不 import cv2 与 mediapipe；
需要视觉库的只有 extract.py 与 mediapipe_hands.py，且都在用到时才导入。
"""
