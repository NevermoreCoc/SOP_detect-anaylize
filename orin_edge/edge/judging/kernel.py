"""唯一判定内核：把「计划」与「观察」比对，产出一轮工序的判定结果。

职责：给定计划快照（plan，由旧标签配置或工艺 + 工位绑定编译而来）与某一来源、某一时间窗内的
观察（observations），判定每个步骤的完成情况、顺序问题、返工、待复核以及下一步可做项。
输入输出：入参是 Plan 与 Observation 序列加一轮的起止时间；出参是纯 dict（`status`、
`requirements`、`issues`、`rework`、`uncertain_intervals`、`tolerated_gaps`、`next_steps`、
`timeline`、`log` 等），看板、轮记录与上报只读消费，不另做判定。
判定口径：
- 前置：前置步骤必须在本次操作开始前已完成；早于前置的操作若之后在同一位置有效重做，
  记为「返工」，不判异常；前置可能发生在未观测时段则转「待复核」，不判顺序异常。
- 数量：只认同一次观察内明确完成的累计数，不同片段／来源不相加；同动作同目标的重叠证据合并成一次。
- 间隙：未观测时段从不视为空闲或「没做」；只有配置了容忍上限、间隙足够短、其中没有隐藏的候选时才算容忍。
- 待复核：证据冲突、完成状态／位置／数量／测量不足、未知动作等一律进 `uncertain_intervals`，宁可复核不误判。
边界：只做判定，不读视频、不做识别、不依赖任何计算机视觉库文件；观察里的工艺版本不参与判定，
计划快照与来源、时间窗由调用方固定。

拆分后的模块：
- models.py：计划、步骤、观察等数据结构；
- validate.py：计划自洽性校验；
- interval.py：观察裁剪、区间运算与发生合并；
- evidence.py：完成证据、要求时刻与步骤归属；
- evaluate.py：一轮判定主流程；
- compile.py：工艺／绑定编译与校验。
"""
from edge.judging.compile import compile_recipe, recipe_errors
from edge.judging.evaluate import evaluate
from edge.judging.evidence import match_steps, merge_repeats, next_steps, requirement_time
from edge.judging.models import (
    EPS, MEASUREMENT_SOURCES, SCOPES, Observation, Occurrence, Plan, Prerequisite, Step,
)
from edge.judging.validate import validate_plan

__all__ = [
    'EPS', 'MEASUREMENT_SOURCES', 'SCOPES', 'Observation', 'Occurrence', 'Plan', 'Prerequisite', 'Step',
    'compile_recipe', 'evaluate', 'match_steps', 'merge_repeats', 'next_steps', 'recipe_errors',
    'requirement_time', 'validate_plan',
]
