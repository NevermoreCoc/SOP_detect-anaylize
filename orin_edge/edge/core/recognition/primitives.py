"""帧级识别原语与去抖成段。

职责：把一帧的事实（检测框、抓握点、笔关键点）按条件判成状态，再把逐帧状态整理成段。
三值逻辑（关键约束）：每个原语逐帧返回 True、False 或 None——None 表示「判断所需的东西没看到」，
既不等于成立也不等于不成立；后续的去抖、投票、被挡保持都依赖这个区分，不能把 None 当 False。
输入输出：入参是 Frame（把工艺里的逻辑对象通过工位绑定解析成框）与条件参数；出参是三值状态，
成段函数返回 (起始帧, 结束帧（不含）, 是否完成)。
边界：只做逐帧判断与分段，不做工序判定；停顿时长、数量等业务口径由工艺配置决定。
"""
import math

from edge.core.facts.hands import box_distance
from edge.core.facts.pen import tip_in_region, tip_on_box
from edge.settings import SETTINGS

OCCLUSION_REACH = SETTINGS['recognition']['occlusionReach']   # 手到框的距离不超过框对角线的这个比例，就算手在物体处


def intersects(a, b):
    """两个框是否有正面积的重叠（只贴边不算）。"""
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def overlap_area(a, b):
    """两个框的重叠面积；不重叠为 0。"""
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def center(box):
    """框的中心点 (x, y)。"""
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


class Frame:
    """一个采样帧：各模型的检测结果、手部抓握点与关键点记录。

    time_s: 帧时刻（秒）；predictions: {模型 id: [预测]}；grips: [(x, y)]，没检测到手时为空；
    keypoints: {模型 id: 记录或 None}，缺键表示该时刻模型没有输出；
    objects: 工位绑定里的对象登记（逻辑对象 → 模型与类别）；hands: 每只手的 hand_facts()，
    没有关键点时只有抓握点可用。
    previous: 上一帧（由 link 串起来），供需要回看的条件使用。
    """

    def __init__(self, time_s, predictions, grips, keypoints, objects, hands=None):
        self.time_s = time_s
        self.predictions = predictions    # {模型 id: [预测]}
        self.grips = grips                # [(x, y)]；没检测到手时为空
        self.keypoints = keypoints        # {模型 id: 记录或 None}；缺键表示该时刻没有预测
        self.objects = objects            # 工位绑定的对象登记
        # 每只手的 hand_facts()（抓握点、手腕、弯曲度）；没有关键点时只知道抓握点。
        self.hands = hands if hands is not None else [{'grip': g, 'wrist': None, 'curl': None} for g in grips]
        self.previous = None              # 上一采样帧（见 link）

    def all_boxes(self, obj):
        """该对象的全部框，置信度从高到低，元素为 (框, 置信度)。类别由绑定登记决定。"""
        spec = self.objects[obj]
        found = [(p['bbox_xyxy'], p['confidence']) for p in self.predictions.get(spec['model'], [])
                 if p['class_name'] in spec['classes']]
        return sorted(found, key=lambda x: -x[1])

    def boxes(self, obj):
        """用于判定的框：单实例对象只取最可信的一个；多实例对象返回全部。"""
        found = [b for b, _ in self.all_boxes(obj)]
        return found[:1] if self.objects[obj].get('instances', 'single') == 'single' else found

    def best(self, obj):
        """该对象最可信的框；没检测到返回 None。"""
        found = self.all_boxes(obj)
        return found[0][0] if found else None

    def keypoint(self, obj):
        """(predicted, record)：predicted 为 False 表示关键点模型在该时刻没有输出（不是「没有笔头」）。"""
        model = self.objects[obj].get('keypoints')
        if model is None or model not in self.keypoints:
            return False, None
        return True, self.keypoints[model]


def link(frames):
    """把每个帧串到它前面那一帧上，供需要回看的条件使用。返回同一个列表。"""
    for before, after in zip(frames, frames[1:]):
        after.previous = before
    return frames


def history(frame, count):
    """本帧之前的 count 帧，最新的在前（序列开头时不足 count 帧）。"""
    out, prev = [], frame.previous
    while prev is not None and len(out) < count:
        out.append(prev)
        prev = prev.previous
    return out


def is_held(box, grips, ratio):
    """任一抓握点到框的距离不超过 ratio × 框对角线，就算「抓着」这个框（与尺度无关）。"""
    diagonal = ((box[2] - box[0]) ** 2 + (box[3] - box[1]) ** 2) ** .5
    return any(box_distance(g, box) <= ratio * diagonal for g in grips)


def gripping(frame, min_curl=None):
    """握紧程度达到 min_curl 的手的抓握点；所有手的弯曲度都未知时返回 None。

    min_curl 为 None 表示不按弯曲度过滤，直接返回全部抓握点。
    """
    if min_curl is None:
        return frame.grips
    known = [h for h in frame.hands if h.get('curl') is not None]
    if not known:
        return None
    return [h['grip'] for h in known if h['curl'] >= min_curl]


def held(params, frame, ratio):
    """是否「拿着」参数指定的对象，三值返回。

    params: {'anyOf': [...]} 或 {'allOf': [...]}，可选 'minCurl'；frame: 当前帧；ratio: 抓握距离容差比例。
    anyOf：任一对象被抓住即 True；allOf：每个列出的对象都要被抓住（任一确认没抓着就是 False）。
    关键约束：没有手、或弯曲度未知（且要求看弯曲度）、或对象没检测到时返回 None，而不是 False。
    """
    if not frame.grips:
        return None
    grips = gripping(frame, params.get('minCurl'))
    if grips is None:
        return None
    if 'anyOf' in params:
        present = [b for obj in params['anyOf'] for b in frame.boxes(obj)]
        if not present:
            return None
        return any(is_held(b, grips, ratio) for b in present)
    for obj in params['allOf']:
        candidates = frame.boxes(obj)
        if not candidates:
            return None
        if not any(is_held(b, grips, ratio) for b in candidates):
            return False
    return True


def _held_any(objects, frame, ratio):
    """只关心「其中任一对象被抓住」的便捷包装。"""
    return held({'anyOf': objects}, frame, ratio)


def picked_up(params, frame, ratio):
    """「拿起来」的瞬间：此刻抓着，且最近 withinFrames 帧内出现过没抓着。

    思路（来自 Wang, Liu & Hsu, IJAMT 2026，其动作都是存在性变化「GPU 1>>0, HoldingGPU 0>>1」）：
    只在状态由「没抓着」翻成「抓着」后的约 withinFrames 帧内为 True。
    params: {'objects': [...], 'withinFrames': n}；frame: 当前帧；ratio: 抓握距离容差比例。
    三值：此刻不是 True 就按此刻的值返回；历史里全为 None（都没看到）时返回 None。
    """
    now = _held_any(params['objects'], frame, ratio)
    if now is not True:
        return now
    before = [_held_any(params['objects'], f, ratio) for f in history(frame, params.get('withinFrames', 10))]
    if False in before:
        return True
    return None if all(s is None for s in before) else False


def put_down(params, frame, ratio):
    """「放下」的瞬间：此刻没抓着，且最近 withinFrames 帧内出现过抓着。

    参数与三值语义同 picked_up；判断不了（此刻结果未知）时返回 None。
    """
    now = _held_any(params['objects'], frame, ratio)
    if now is not False:
        return None if now is None else False
    before = [_held_any(params['objects'], f, ratio) for f in history(frame, params.get('withinFrames', 10))]
    if True in before:
        return True
    return None if all(s is None for s in before) else False


def hand_motion(params, frame):
    """手在物体附近相对它持续运动（擦拭、转动），看最近 withinFrames 帧的轨迹。

    思路：位置用「最近的抓握点相对物体框中心」表示，并按物体对角线归一化，
    这样物体随手动、随手转都不会被算成运动。
    params: {'near': [...], 'withinFrames': n, 'reach': 手离框的容差比例,
    'minSpeed': 每帧平均位移下限, 'minBackAndForth': 路径长度与净位移之比下限}；
    比值 1 表示一条直线，越大表示来回越多。业务取值由工艺配置决定。
    三值：看到物体与近处手的帧不足一半时返回 None；速度不够或来回不够返回 False。
    """
    window = params.get('withinFrames', 10)
    reach = params.get('reach', OCCLUSION_REACH)
    points = []
    for f in [frame] + history(frame, window - 1):
        box = next((b for obj in params['near'] for b in f.boxes(obj)), None)
        if box is None or not f.grips:
            points.append(None)
            continue
        diagonal = math.hypot(box[2] - box[0], box[3] - box[1]) or 1.0
        near = [g for g in f.grips if box_distance(g, box) <= reach * diagonal]
        if not near:
            points.append(None)
            continue
        c = center(box)
        g = min(near, key=lambda p: box_distance(p, box))
        points.append(((g[0] - c[0]) / diagonal, (g[1] - c[1]) / diagonal))
    seen = [p for p in points if p is not None]
    if len(seen) < max(2, window // 2):
        return None
    path = sum(math.dist(a, b) for a, b in zip(seen, seen[1:]))
    if path / (len(seen) - 1) < params.get('minSpeed', 0.02):
        return False
    back_and_forth = params.get('minBackAndForth')
    if back_and_forth is not None and path / max(math.dist(seen[0], seen[-1]), 1e-6) < back_and_forth:
        return False
    return True


def not_held(params, frame, ratio):
    """是否「没拿着」参数列出的任何一个对象；没有手时返回 None（看不见手不算放下）。

    每个对象只取判定用的框（单实例取最可信的一个），与 held 的判定口径一致。
    """
    if not frame.grips:
        return None
    return not any(is_held(b, frame.grips, ratio) for obj in params['objects'] for b in frame.boxes(obj))


def seen(params, frame):
    """列出的对象里任一个在本帧被检测到。永远不会有 None：没检测到就是没看到。"""
    return any(frame.boxes(obj) for obj in params['objects'])


def not_seen(params, frame):
    """列出的对象一个都没检测到：配上一段长的去抖，用来判断「离开台面且不再回来」。"""
    return not seen(params, frame)


def contact(params, frame, min_keypoint_confidence):
    """接触事实，返回 (状态, hits, 面积)：hits 是被碰到的 (对象, 框)，面积是最大重叠面积。

    params: {'from': [...], 'to': [...], 'point': 'box'|'tip', 'absentTarget': ...}；
    frame: 当前帧；min_keypoint_confidence: 关键点模型的最低框置信度。
    两种判定口径：point 为 'tip' 时用笔头点是否落在目标框上（需要关键点记录）；否则看框与框是否相交。
    关键约束：来源没检测到返回 None；目标没检测到按 absentTarget 的配置（'unknown' 表示未知）
    返回 None 或 False，而不是当作「没接触」。
    面积只在框判定时才有意义（tip 判定恒为 0.0），供互斥组裁决用。
    """
    targets = [(obj, b) for obj in params['to'] for b in frame.boxes(obj)]
    absent = None if params.get('absentTarget', 'unknown') == 'unknown' else False
    if params.get('point', 'box') == 'tip':
        predicted, record = frame.keypoint(params['from'][0])
        if not predicted or record is None or record['box_conf'] < min_keypoint_confidence:
            return None, [], 0.0
        if not targets:
            return absent, [], 0.0
        hits = [(obj, b) for obj, b in targets if tip_on_box(record, b, min_keypoint_confidence)]
        return bool(hits), hits, 0.0
    sources = [b for obj in params['from'] for b in frame.boxes(obj)]
    if not sources:
        return None, [], 0.0
    if not targets:
        return absent, [], 0.0
    hits = [(obj, b) for obj, b in targets if any(intersects(s, b) for s in sources)]
    area = max((overlap_area(s, b) for s in sources for _, b in targets), default=0.0)
    return bool(hits), hits, area


def region_box(frame, region):
    """区域条件的判定区：取 region.of 对象的框，part 为 'upperHalf' 时只取上半部；对象没看到返回 None。"""
    box = frame.best(region['of'])
    if box is None:
        return None
    if region.get('part', 'box') == 'upperHalf':
        box = [box[0], box[1], box[2], (box[1] + box[3]) / 2]
    return box


def in_region(params, frame, min_keypoint_confidence):
    """主体是否落在区域内，三值返回。

    params: {'subject': ..., 'region': {'of', 'part', 'rimMargin'}, 'point': 'box'|'hiddenTip'}；
    frame: 当前帧；min_keypoint_confidence: 笔头预测的最低框置信度。
    两种口径：'hiddenTip' 看笔头不可见的落点是否在区域内（区域上沿按 rimMargin 上抬）；
    否则看主体框与区域框是否相交。主体或区域没看到时返回 None。
    """
    region = params['region']
    if params.get('point', 'box') == 'hiddenTip':
        predicted, record = frame.keypoint(params['subject'])
        if not predicted:
            return None
        box = region_box(frame, region)
        if box is None:
            return None
        # rimMargin 按整个对象高度的比例算：笔头被挡时标注点落在罐沿上。
        full = frame.best(region['of'])
        margin = region.get('rimMargin', 0) * (full[3] - full[1])
        return tip_in_region(record, [box[0], box[1] - margin, box[2], box[3]], min_keypoint_confidence)
    subject = frame.best(params['subject'])
    box = region_box(frame, region)
    if subject is None or box is None:
        return None
    return intersects(subject, box)


def identities(frame, obj, rule):
    """该对象当前可见的框各自是哪个物理目标：{框的元组: 目标}；无法判断时返回空 dict。

    rule: 绑定的身份规则（'single' 直接给唯一目标；'nearer_to' 按离参照物远近区分 nearer／farther）。
    关键约束：按远近区分时必须两个候选都在同一帧里，且参照物也可见；两者距离几乎相同则判不出。
    业务口径（哪个目标算近）由工位绑定配置决定。
    """
    if rule['rule'] == 'single':
        return {tuple(b): rule['target'] for b in frame.boxes(obj)}
    reference = frame.best(rule['reference'])
    candidates = [b for b, _ in frame.all_boxes(obj)][:2]
    if reference is None or len(candidates) < 2:
        return {}
    rc = center(reference)
    a, b = sorted(candidates, key=lambda box: math.dist(center(box), rc))
    if math.isclose(math.dist(center(a), rc), math.dist(center(b), rc)):
        return {}
    return {tuple(a): rule['nearer'], tuple(b): rule['farther']}


def occluded(frames, objects, ratio=OCCLUSION_REACH, max_age=None):
    """逐帧给出「被挡住」标记：这些对象都没检测到，但手正停在它上次出现的位置上。

    思路（来自 EricPomerantz/SOP 的 scene/builder.py，commit 3f004fd）：手盖在那个位置说明物体是被
    挡住而不是消失了；既没有手也没有物体时保持未知（不是「不在」）。
    frames: Frame 列表；objects: 对象名；ratio: 手离框的容差比例；max_age: 上一次看见最多回溯几帧。
    返回：与 frames 等长的布尔列表。
    """
    last, out = {}, []
    for i, frame in enumerate(frames):
        hidden = False
        for obj in objects:
            found = frame.boxes(obj)
            if found:
                last[obj] = (i, found)
            elif frame.grips and obj in last and (max_age is None or i - last[obj][0] <= max_age):
                hidden = hidden or any(is_held(box, frame.grips, ratio) for box in last[obj][1])
        out.append(hidden)
    return out


def hold_occluded(states, hidden, max_hold):
    """被挡住标记为真的未知帧沿用上一个已知状态，最多连续 max_hold 帧。

    states: 三值状态序列；hidden: 被挡住标记（见 occluded）；max_hold: 最多保持几帧。
    关键约束：普通的未知帧（什么都没看到）会终止保持——之前的已知状态不能跨过它延续；
    没有可沿用的状态时仍返回 None（未知）。
    """
    out, last, held = [], None, 0
    for state, is_hidden in zip(states, hidden):
        if state is not None:
            last, held = state, 0
            out.append(state)
        elif is_hidden and last is not None and held < max_hold:
            held += 1
            out.append(last)
        else:
            last = None if not is_hidden else last
            out.append(None)
    return out


def vote(states, window):
    """滚动投票：取最近 window 帧（含本帧）里已知状态的多数。

    思路（来自 Wang, Liu & Hsu, IJAMT 2026 的滚动投票）：单帧闪烁不再打断去抖的连续计数。
    只用过去的帧，因此可以在线运行；代价是开始与结束会往后挪约半个窗口。
    关键约束：平票沿用上一次的输出；窗口里全为 None 时结果仍为 None（未知）。
    """
    out, previous = [], None
    for i in range(len(states)):
        recent = [s for s in states[max(0, i - window + 1):i + 1] if s is not None]
        yes, no = recent.count(True), recent.count(False)
        current = None if not recent else True if yes > no else False if no > yes else previous
        out.append(current)
        previous = current
    return out


def runs(times, states, debounce, max_unknown=None, exit_debounce=None, require_exit=True):
    """在三值状态上做去抖，切出「inside」段。

    times: 逐帧时刻；states: 逐帧三值状态；debounce: 进入所需的连续帧数；max_unknown: 允许连续多少未知帧。
    exit_debounce: 离开所需的连续帧数（默认与 debounce 相同），可以做到「进快出慢」或相反。
    require_exit: True 时段必须前后都看到过「不在」才算完成；False 时只要看到进入就算完成，
    用于「一旦达成便持续成立」的结果（装好的零件不会自己掉下来）。
    关键约束：未知帧既不进入也不离开，并且会打断去抖的连续计数——「连续」是在时间上连续。
    返回：[(起始帧, 结束帧（不含）, 是否完成)]。
    """
    exit_debounce = debounce if exit_debounce is None else exit_debounce
    out, inside, start, seen_outside, streak_in, streak_out = [], False, None, False, [], []
    unknown, last_true = 0, None
    for i, state in enumerate(states):
        if state is None:
            streak_in, streak_out = [], []
            unknown += 1
            if inside and max_unknown is not None and unknown > max_unknown:
                out.append((start, last_true + 1, False if require_exit else entered_after_outside))
                inside, seen_outside = False, False
            continue
        unknown = 0
        if state:
            last_true = i
        if not inside:
            if state:
                streak_in.append(i)
                if len(streak_in) >= debounce:
                    inside, start, streak_out = True, streak_in[0], []
                    entered_after_outside = seen_outside
            else:
                streak_in, seen_outside = [], True
        else:
            if state:
                streak_out = []
            else:
                streak_out.append(i)
                if len(streak_out) >= exit_debounce:
                    out.append((start, streak_out[0], entered_after_outside))
                    inside, streak_in, seen_outside = False, [], True
    if inside:
        out.append((start, len(states), False if require_exit else entered_after_outside))
    return out


def refine_runs(times, spans, step, merge_gap_s=None, min_run_s=None):
    """把同一检查项间隔不超过 merge_gap_s 的段合并，再丢掉短于 min_run_s 的段。

    times: 逐帧时刻；spans: runs() 的输出；step: 最后一帧之后的一步时长（算段尾用）。
    merge_gap_s / min_run_s: 不填（None）就跳过对应步骤；具体取值由工艺配置决定。
    关键约束：合并后的段只有在每一段都完成时才算完成。
    返回：新的 [(起始帧, 结束帧（不含）, 是否完成)]。
    """
    end_of = lambda j: times[j] if j < len(times) else times[-1] + step  # noqa: E731
    out = []
    for a, b, complete in spans:
        if out and merge_gap_s is not None and times[a] - end_of(out[-1][1]) <= merge_gap_s + 1e-9:
            out[-1] = (out[-1][0], b, out[-1][2] and complete)
        else:
            out.append((a, b, complete))
    if min_run_s is not None:
        out = [(a, b, c) for a, b, c in out if end_of(b) - times[a] >= min_run_s - 1e-9]
    return out
