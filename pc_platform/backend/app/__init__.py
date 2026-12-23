"""PC 平台后端（单一 `app` 包，按功能分层）。

表现层
  api.py            HTTP 路由
  protocol.py       PC → Orin HTTP 客户端

应用层
  publish.py        草稿与发布
  runs/             本地运行闭环：pipeline（运行）、jobs（后台任务）、judgment（判定接口）、
                    regression（回归对比）、compare（运行差异）
  models/           模型清单、单帧试跑与登记
  station/          工位配置、换型、工单、模型下发、实时控制
  reporting/        下发留痕与异常报表
  storage.py        平台数据读写（platform_data：运行、事实、预览、回归、下发记录）

领域层
  kernel.py         判定内核
  requirements.py   要求校验
  configs.py        已发布配置存储、结构校验、动作库
  recognition/      识别：手部事实 → 识别原语 → 识别引擎
  analysis/         事实提取、流程分析与运行视图
  video/            录像登记、轮次切分、真值时间线、区域与轨道

数据与训练
  dataset/          数据集构建与标注
  training/         训练、调参、测速
  render/           评审视频渲染

基础层
  paths.py、project_config.py、utils.py

`pc_platform/serve.py` 是进程入口，调用 `app.api:create_app` 并用 uvicorn.run 启动；识别与判定源码与 Orin 同源，PC 只做离线复算。
"""
