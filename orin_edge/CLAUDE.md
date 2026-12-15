# CLAUDE.md

本仓库给 AI agent 的工作说明见 [AGENTS.md](AGENTS.md)（本文件只保留硬性约束）。

- 本仓库只实现 Jetson AGX Orin 工位端，PC 的编排／训练／真值／发布功能不要加进来。
- 判定只在 `edge/core/kernel.py`；业务阈值与判据不编造，需要时先问。
- 先说计划再改；新模块配单元测试；提交前跑 `python -m unittest discover -s tests`。
- 不删改 `examples/input/` 原始视频与 `data/` 历史登记；行尾 LF。
