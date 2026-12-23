"""判定层。

kernel.py 是唯一判定内核入口，对外导出判定接口；内部拆分为：
models.py（数据结构）、validate.py（计划校验）、interval.py（区间与发生合并）、
evidence.py（完成证据与步骤归属）、evaluate.py（一轮判定主流程）、compile.py（工艺／绑定编译）。
其他模块只读内核结果，不自行编写判定规则。
"""
