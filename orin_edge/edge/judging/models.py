"""判定内核的数据结构：计划、步骤、观察与内部发生记录。"""
from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-6
SCOPES = ('all', 'same_target')
MEASUREMENT_SOURCES = ('manual', 'device')


@dataclass(frozen=True)
class Prerequisite:
    """一个前置条件：本步骤开始前必须已完成的父步骤。

    parents: 父步骤 key 的元组，必须全部满足（没有「任一即可」的语义）。
    scope: 'all' 只看父步骤整体是否完成，与位置无关；'same_target' 按同一物理目标逐一核对，
        要求父步骤的必做目标覆盖本步骤的该目标（该约束在 validate_plan 里校验）。
    """

    parents: tuple
    scope: str = 'all'


@dataclass(frozen=True)
class Step:
    """计划里的一个步骤：由一个工艺检查项（或旧标签）编译而来。

    key: 唯一标识；旧标签配置里是整数标签，工艺配方里是检查项 id。
    name: 展示名，判定结果与问题文本都用它。
    action / subject: 动作名与作用对象，判定的第一步就是把观察按这两者归属到步骤。
    targets: 本步骤可能作用的物理目标（工位绑定解析后的目标名）。
    coverage_targets: 必须逐个完成的目标；为空表示不考核位置覆盖。
    required_units: 次数类要求的最少数量；None 表示不限次数。
    requires_completion: True 时必须有明确完成证据，不接受「无完成标志」的推测。
    prerequisites: 前置条件元组，元素为 Prerequisite。
    measurement: 测量要求 {'value','unit','required_for_completion'}；None 表示不限。
    infer_single_target: 绑定只解析出一个目标时，允许据此补出观察缺失的位置。
    evidence_sources: 若非空，只有这些来源（例如 'manual'）的状态能确认完成，其余只作提示。
    min_duration_s / max_duration_s: 单次持续时间的上下限，超界只报提示类问题，不影响完成判定。
    label: 展示用的旧标签编号。
    """

    key: object                    # 旧标签配置用整数标签，工艺配方用实例 id
    name: str
    action: str
    subject: str | None = None
    targets: tuple = ()            # 本步骤可能作用的物理目标
    coverage_targets: tuple = ()   # 必须逐个完成的目标
    required_units: int | None = None
    requires_completion: bool = False
    prerequisites: tuple = ()
    measurement: dict | None = None   # {'value','unit','required_for_completion'}
    infer_single_target: bool = False  # 只绑定了一个目标时，用它补出观察缺失的位置
    evidence_sources: tuple = ()       # 非空时只有这些状态（如 'manual'）能确认完成
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    label: int | None = None

    @property
    def needs_explicit(self):
        """是否有「明说才成立」的完成要求：要看完成标志、位置覆盖或次数时，默认为不算完成。"""
        return bool(self.requires_completion or self.coverage_targets or self.required_units)


@dataclass(frozen=True)
class Plan:
    """一次判定使用的计划快照：步骤集合加顺序、数量等整体规则。

    name: 展示名。
    steps: Step 元组，按预期顺序排列。
    order_mode: 'dependencies' 只按前置依赖判定；'strict' 还要求整体出现顺序与 steps 一致。
    allow_repeats: False 时同一步骤同一目标重复出现会报 repeated_step。
    max_tolerated_gap_s: 未观测间隙的容忍上限（秒）；None 表示任何间隙都需复核，具体取值由工艺配置决定。
    strict_vocabulary: True 时，可信但计划里没有的动作标签转复核。
    has_requirements: 是否考核完成要求；False 时只看步骤是否出现，不看是否完成。
    recipe_id / recipe_version / binding_id / binding_version: 计划来源版本，随结果一起返回便于追溯。
    sources: 允许的证据来源（工位／录像 id）。
    unrecognised: 工艺里有、但还不能识别所以没纳入步骤的工序名称；不为空时整批最多转待复核，不判合格。
    """

    name: str
    steps: tuple
    order_mode: str = 'dependencies'
    allow_repeats: bool = True
    max_tolerated_gap_s: float | None = None
    strict_vocabulary: bool = False   # True：可信但未定义的动作标签需要复核
    has_requirements: bool = True
    recipe_id: str | None = None
    recipe_version: int | None = None
    binding_id: str | None = None
    binding_version: int | None = None
    sources: tuple = ()
    unrecognised: tuple = ()

    def step(self, key):
        """按 key 取步骤（不存在时抛 StopIteration）。"""
        return next(s for s in self.steps if s.key == key)


@dataclass(frozen=True)
class Observation:
    """一条观察：某来源在 [start_s, end_s] 看到的一个动作及其完成信息。

    source: 证据来源 id，必须与 evaluate 的 source 相同才会被采纳。
    action: 动作名；None 表示这一段什么都没识别出来（无手、未知动作、预热中）。
    subject / target: 对象与物理目标；target 为 None 时用 target_options 表达「其中之一」。
    trusted: 不可信的观察只作候选，永不作为完成证据。
    idle: 可信但无工序动作的背景证据。
    status: 证据来源等级（如 manual／device／candidate），受 Step.evidence_sources 约束。
    completed: True／False／None（None 表示没看清）；units 是本次观察内明确完成的累计数。
    confidence / provider / measurement / label / id: 追溯与展示用的附属信息。
    """

    source: str
    start_s: float
    end_s: float
    action: str | None             # None：没识别出东西（无手、未知、预热中）
    subject: str | None = None
    target: str | None = None
    trusted: bool = True           # 不可信观察永远不作为完成证据
    idle: bool = False             # 可信的背景证据
    status: str = 'manual'
    confidence: float | None = None
    completed: bool | None = None
    units: int | None = None       # 本次观察内明确看到的累计数量
    provider: str = ''
    measurement: dict | None = None
    label: int | None = None
    id: str | None = None
    # 位置未知时动作可能出现的候选目标（例如「两个接头之一」）；候选不算位置覆盖。
    target_options: tuple = ()


@dataclass
class Occurrence:
    """判定内部结构：同一动作、同一目标、时间上重叠或相接的观察合并成的一次「发生」。

    step: 归属的步骤；None 表示没匹配上或没确定归属。
    completed / units / measurement: 合并后的完成状态、数量与测量值；来源冲突时为 None。
    observations: 参与合并的观察；conflicts: 合并时发现的冲突说明。
    clipped: 是否被本轮时间窗截断（截断后不再采信完成与数量）。
    validity: 'valid' 有效；'wrong_order' 顺序异常；'uncertain_prerequisite' 前置证据不足需复核。
    reasons: 逐条可读的判定原因。
    decision: 最终处理方式（accepted／extra／duplicate／rework／wrong_order／review 等）。
    target_options: 未确定具体目标时的候选目标，不作为位置覆盖。
    """

    step: Step | None
    action: str
    subject: str | None
    target: str | None
    start_s: float
    end_s: float
    completed: bool | None
    units: int | None
    measurement: dict | None
    observations: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    clipped: bool = False
    validity: str = 'valid'        # valid（有效）｜wrong_order（顺序异常）｜uncertain_prerequisite（前置证据不足）
    reasons: list = field(default_factory=list)
    decision: str = ''
    target_options: tuple = ()

