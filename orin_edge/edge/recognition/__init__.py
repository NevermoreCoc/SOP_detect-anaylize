"""识别层：把画面事实 + 工艺 + 工位绑定变成内核可读的观察（observations）。

职责：逐帧条件判定（primitives）、按检查项去抖成段（runs）、与标准顺序对齐（alignment），
最后产出平台线格式的观察与逐帧状态。
输入输出：输入是 facts 记录、已发布工艺与工位绑定；输出是 observations 列表与逐帧状态。
边界：只产出「看到了什么」，不做工序判定（判定只在 edge.judging.kernel）；
本层不读视频、不加载模型，视觉库只在 facts 层用到。
"""
