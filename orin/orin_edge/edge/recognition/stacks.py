"""油箱摞跟踪：把每帧的油箱框变成编号稳定的“摞”，并给出一批作业的起止。

职责：现场台面上同时放着几摞同型号油箱，一个检测框通常是一整摞；本模块逐帧把框对到已有的摞上，
被人挡住时保留上次位置，搬走后注销，并据此判断一批从何时开始、何时结束。
输入输出：入参是时刻与油箱框列表（像素坐标）；出参是当前各摞的编号与位置，以及批次事件。
边界：只做几何跟踪，不看画面、不加载模型、不出现检测器类别名，也不做工序判定。
关键约束：偶尔一摞会被检测成好几个单层框，这些框都归到同一摞；人离开工位不影响批次，
只有台面上一摞都看不到并持续一段时间，才算这一批结束。取流中断（相邻两帧隔得太久）的那段时间
没有画面，不算“看不到”，恢复后继续跟同一批。
"""
import math

# 开发默认值（按 2026-12-19 四段现场录像的画面情况取定，未经验收），调用方可逐项覆盖。
STACK_DEFAULTS = {
    'minConfidence': 0.5,    # 油箱框参与跟踪的最低置信度
    'confirmS': 1.0,         # 新位置连续出现这么久才立为一摞，滤掉闪现的误检
    'matchOverlap': 0.5,     # 新框与已有摞的重叠面积占较小者的比例达到它，就归到该摞
    'matchDistance': 0.8,    # 或者中心距离不超过该摞框对角线的这个比例（被一下推远、转动时用）
    'recentS': 1.5,          # 这么久以内看到过的摞算“刚刚还在”，优先认领附近的框
    'carryDistance': 1.5,    # “刚刚还在”的摞被搬走时移动快，中心距离放宽到对角线的这个比例
    'returnIou': 0.6,        # 久未看到的摞在原地重新露出来：与上次位置的交并比达到它就先认回去
    'layerOverlap': 0.35,    # 摞数超出应有数时，重叠达到这个比例的两项当作同一摞的不同层合并
    'removedAfterS': 45.0,   # 单独一摞看不到超过这么久才算搬走（比常见的俯身遮挡更长）
    'emptyTableS': 10.0,     # 所有摞同时看不到超过这么久，算台面清空、本批结束
}
BREAK_S = 2.0   # 相邻两帧隔得比这更久，按取流中断处理


def center(box):
    """框的中心点 (x, y)。"""
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def area(box):
    """框的面积；宽或高为负时按 0 计。"""
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def overlap_share(a, b):
    """两框重叠面积占较小框面积的比例（0～1）；单层框套在整摞框里时接近 1。"""
    shared = area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])
    smaller = min(area(a), area(b))
    return shared / smaller if smaller > 0 else 0.0


def iou(a, b):
    """两框的交并比（0～1）；同一摞原地再次出现时接近 1，别的摞路过时明显偏低。"""
    shared = area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])
    total = area(a) + area(b) - shared
    return shared / total if total > 0 else 0.0


def union(boxes):
    """包住所有框的最小框。"""
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


class StackTracker:
    """逐帧跟踪各摞油箱；线程不安全，由采样线程独占使用。

    settings: 覆盖 STACK_DEFAULTS 的项；含未知项时抛 ValueError，避免拼错后静默失效。
    expected: 台面上应有几摞；给了才会在超出时合并相叠的单层框（见 join_layers）。
    """

    def __init__(self, settings=None, expected=None):
        unknown = set(settings or {}) - set(STACK_DEFAULTS)
        if unknown:
            raise ValueError(f'未知的油箱跟踪参数：{sorted(unknown)}')
        self.settings = {**STACK_DEFAULTS, **(settings or {})}
        self.expected = expected
        self.batch, self.batch_start = 0, None
        self.stacks, self.pending = [], []
        self.issued, self.previous = 0, None

    def assign(self, boxes, known, reach):
        """把框分给 known 里的各项，返回 ([(项, [框…])], 没人认领的框)。

        先按重叠分：一项可认领多个框（整摞被拆成单层框时）。再按中心距离把剩下的框分给还没有框的项，
        每项至多一个，近的先分——一摞被推远时靠这一步接上，又不会把旁边新来的一摞并进来。
        reach: 中心距离的上限，按该项框对角线的比例。
        """
        taken, rest = {}, []
        for box in boxes:
            best = max(((overlap_share(box, k['box']), -i) for i, k in enumerate(known)), default=None)
            if best and best[0] >= self.settings['matchOverlap']:
                taken.setdefault(-best[1], []).append(box)
            else:
                rest.append(box)
        near = sorted((math.dist(center(box), center(k['box'])) / (math.dist(k['box'][:2], k['box'][2:]) or 1.0), i, j)
                      for i, k in enumerate(known) if i not in taken for j, box in enumerate(rest))
        used = set()
        for distance, i, j in near:
            if distance <= reach and i not in taken and j not in used:
                taken[i] = [rest[j]]
                used.add(j)
        return [(known[i], group) for i, group in taken.items()], [b for j, b in enumerate(rest) if j not in used]

    def join_layers(self, ready):
        """识别刚启动就赶上一摞被拆成单层框时，每层都会想立一摞；超出应有摞数就把重叠最多的两项合并。

        比较的是原始的单层框，不拿并好的大框比，免得越并比例越低。
        ready: 这一刻要立项的候选，会原地去掉被并走的；返回 stack_merged 事件（已有编号的摞被并走时）。
        """
        events, layers = [], {id(k): [k['box']] for k in self.stacks + ready}
        while self.expected and len(self.stacks) + len(ready) > self.expected:
            items = self.stacks + ready
            share, i, j = max((overlap_share(a, b), -i, -j) for j in range(len(items)) for i in range(j)
                              for a in layers[id(items[i])] for b in layers[id(items[j])])
            if share < self.settings['layerOverlap']:
                break
            keep, drop = items[-i], items[-j]
            layers[id(keep)] += layers[id(drop)]
            keep.update(box=union([keep['box'], drop['box']]), first=min(keep['first'], drop['first']),
                        last=max(keep['last'], drop['last']))
            if 'id' in keep:
                keep['unseen'] = min(keep['unseen'], drop.get('unseen', 0.0))
                keep['visible'] = keep['visible'] or drop.get('visible', True)
            if 'id' in drop:
                self.stacks.remove(drop)
                events.append({'type': 'stack_merged', 't': drop['last'], 'stack': drop['id'], 'into': keep['id']})
            else:
                ready.remove(drop)
                self.pending.remove(drop)
        return events

    def update(self, t, boxes):
        """推进到时刻 t，返回本帧事件列表。

        t: 流内秒数，须递增；boxes: [(框, 置信度)]。
        事件：batch_started、stack_added、stack_merged、stack_removed、batch_ended；时间取实际发生的时刻
        （第一次出现、最后一次看到），而不是确认的时刻。
        """
        s, events = self.settings, []
        boxes = [list(b) for b, confidence in boxes if confidence >= s['minConfidence']]
        step = 0.0 if self.previous is None else t - self.previous
        self.previous = t
        if step <= BREAK_S:
            for k in self.stacks:
                k['unseen'] += step
        recent = [k for k in self.stacks if k['unseen'] <= s['recentS']]
        stale = [k for k in self.stacks if k not in recent]
        overlapping, fresh = self.assign(boxes, recent, 0)
        # 久未看到的摞在原地露出来，先认回去；剩下的才可能是“刚刚还在”的摞被搬动到了别处
        back = []
        for stack in stale:
            box = max(fresh, key=lambda b: iou(b, stack['box']), default=None)
            if box is not None and iou(box, stack['box']) >= s['returnIou']:
                back.append((stack, [box]))
                fresh.remove(box)
        placed = [k for k, _ in overlapping + back]
        moved, fresh = self.assign(fresh, [k for k in recent if k not in placed], s['carryDistance'])
        late, fresh = self.assign(fresh, [k for k in stale if k not in placed], s['matchDistance'])
        for stack in self.stacks:
            stack['visible'] = False
        for stack, group in overlapping + back + moved + late:
            stack.update(box=union(group), last=t, visible=True, unseen=0.0)
        self.pending = [p for p in self.pending if t - p['last'] <= s['confirmS']]
        confirmed, fresh = self.assign(fresh, self.pending, s['matchDistance'])
        for candidate, group in confirmed:
            candidate.update(box=union(group), last=t)
        self.pending += [{'box': box, 'first': t, 'last': t} for box in fresh]
        ready = [p for p in self.pending if p['last'] == t and p['last'] - p['first'] >= s['confirmS']]
        events += self.join_layers(ready) if ready else []
        for p in sorted(ready, key=lambda p: center(p['box'])[1]):   # 同时立项时按画面从上到下编号
            self.pending.remove(p)
            if not self.stacks and self.batch_start is None:
                self.batch, self.batch_start, self.issued = self.batch + 1, p['first'], 0
                events.append({'type': 'batch_started', 't': p['first'], 'batch': self.batch})
            self.issued += 1
            stack = {'id': f'B{self.batch}-S{self.issued}', 'box': p['box'], 'first': p['first'], 'last': t,
                     'visible': True, 'unseen': 0.0}
            self.stacks.append(stack)
            events.append({'type': 'stack_added', 't': p['first'], 'stack': stack['id']})
        if self.stacks and all(k['unseen'] >= s['emptyTableS'] for k in self.stacks):
            gone = sorted(self.stacks, key=lambda k: k['last'])
        else:
            gone = [k for k in self.stacks if k['unseen'] >= s['removedAfterS']]
        for stack in gone:
            self.stacks.remove(stack)
            events.append({'type': 'stack_removed', 't': stack['last'], 'stack': stack['id']})
        if gone and not self.stacks:
            events.append({'type': 'batch_ended', 't': gone[-1]['last'], 'batch': self.batch,
                           'start': self.batch_start})
            self.batch_start = None
        return events

    def current(self):
        """当前在台面上的各摞，按画面从上到下：[{'id', 'box', 'visible', 'last'}]；被挡住的给上次位置。"""
        return [{k: stack[k] for k in ('id', 'box', 'visible', 'last')}
                for stack in sorted(self.stacks, key=lambda k: center(k['box'])[1])]
