"""工具动作识别：哪个工具、在哪一摞油箱上、从几秒做到几秒。

职责：不依赖手部关键点（戴手套时基本检不到手），只用“工具框 + 油箱摞的位置”判断作业时段。
两种口径，由调用方按工具指定：
  moving —— 工具离开静置位、正在移动且贴近某一摞，才算作业（扳手、电动工具；台面上一直放着的那把不算）；
  near   —— 工具不管动不动，只要贴近某一摞就算作业（漆罐会放在正在涂的那摞旁边）。
辅助物（如漆笔）单独出现不算作业：它容易误检，只在主工具刚在某一摞旁出现过时用来补漏检。
输入输出：入参是逐帧的工具框与当前各摞；出参是作业段 {tool, stack, start_s, end_s, evidence_s}。
边界：不出现检测器类别名（映射由调用方给），不判断工序对错，也分不出扳手拧的是接头、螺母还是指示器。
时延：判断“静置”要往后看 restS 秒，所以段的输出会晚约 restS + mergeGapS 秒，起止时刻不受影响。
"""
import math
from collections import deque

from edge.recognition.stacks import area, center, overlap_share

MODES = ('moving', 'near')
# 开发默认值（按 2026-12-19 四段现场录像的画面情况取定，未经验收），可整体覆盖，也可在单个工具里覆盖。
ACTION_DEFAULTS = {
    'reachRatio': 0.05,     # 工具框到摞框的间隙不超过画面宽度的这个比例，算贴近
    'restRadiusRatio': 0.01,  # 工具中心在这个范围内（占画面宽度）不变，算没动
    'restS': 4.0,           # 停在原地这么久算静置
    'mergeGapS': 6.0,       # 同一摞上间断不超过这么久，算同一段（转箱、换手）
    'supportS': 10.0,       # 辅助物（如漆笔）只在主工具贴近某一摞后的这么久内才算数
    'switchS': 1.5,         # 贴近另一摞累计这么久，才算换到那一摞（滤掉路过）
    'minActionS': 2.0,      # 短于这么久的段丢弃
}
REST_SHARE = 0.8       # 停留期间，看得到这种工具（且不是别处静置的那把）的帧里至少这么大比例在原地，才算静置
HIDDEN_SHARE = 0.5     # 静置工具被挡住一部分后，剩下的框至少这么大比例还落在原来的框里
REST_FORGET_S = 120.0  # 静置位这么久没再看到工具就忘掉
UNSEEN_S = (2.0, 10.0)  # 手持工具两次被看到之间隔了这么久（下限, 上限），记为“在手但没看清”
BRIEF_LOSS_S = 10.0    # 还没确认静置的位置，这么久没再看到工具就放弃（静置的工具被挡时会断续漏检）


def box_gap(a, b):
    """两框之间的最短间隙（像素）；相交为 0。"""
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return math.hypot(dx, dy)


def stack_beside(box, stacks, reach):
    """放在旁边的东西（漆罐）属于哪一摞：间隙最小的；都超过 reach 返回 None。

    间隙相同（例如压在两摞交界处）时取重叠比例大的，再相同取中心近的。
    """
    scored = [(box_gap(box, s['box']), -overlap_share(box, s['box']), math.dist(center(box), center(s['box'])), s['id'])
              for s in stacks]
    best = min(scored, default=None)
    return best[3] if best and best[0] <= reach else None


def stack_worked_on(box, stacks, reach):
    """手持工具（扳手、电动工具）正在哪一摞上作业；与所有摞的间隙都超过 reach 返回 None。

    长工具常同时贴近两摞，间隙只差几个像素，按间隙判会来回跳；改为把每一摞向外扩 reach，
    取与工具框重叠面积大的——工具主要伸在哪一摞旁边就算哪一摞。重叠也相同时取中心近的。
    """
    scored = []
    for s in stacks:
        x0, y0, x1, y1 = s['box']
        if box_gap(box, s['box']) <= reach:
            grown = [x0 - reach, y0 - reach, x1 + reach, y1 + reach]
            shared = area([max(box[0], grown[0]), max(box[1], grown[1]), min(box[2], grown[2]), min(box[3], grown[3])])
            scored.append((-shared, math.dist(center(box), center(s['box'])), s['id']))
    return min(scored)[2] if scored else None


class RestSpots:
    """记住一种工具的静置位，区分“放着的那把”和“手里的那把”。"""

    def __init__(self, radius, rest_s):
        self.radius, self.rest_s = radius, rest_s
        self.spots = []

    def visit(self, t, box):
        """登记一次出现，返回它所在的位置记录；是否静置（rest）要等后续帧才能确定。"""
        for spot in self.spots:
            same_place = math.dist(center(box), center(spot['box'])) <= self.radius
            # 静置的工具被手或箱体挡住一部分时，框会缩小并偏移，但仍落在原来的框里
            hidden_part = spot['rest'] and overlap_share(box, spot['box']) >= HIDDEN_SHARE and _smaller(box, spot['box'])
            if same_place or hidden_part:
                spot['last'], spot['hits'] = t, spot['hits'] + 1
                break
        else:
            spot = {'box': list(box), 'first': t, 'last': t, 'hits': 1, 'frames': 0, 'rest': False}
            self.spots.append(spot)
        return spot

    def tick(self, t):
        """一帧登记完后调用：更新各位置是否静置，并清掉过期的位置。

        还没确认的位置只和“同样没确认的出现”比：手里的工具来回晃时，会在别处出现而拉低比例。
        """
        moving = any(s['last'] == t and not s['rest'] for s in self.spots)
        for spot in self.spots:
            spot['frames'] += moving or spot['last'] == t
            if spot['last'] - spot['first'] >= self.rest_s and spot['hits'] >= REST_SHARE * spot['frames']:
                spot['rest'] = True
        self.spots = [s for s in self.spots
                      if t - s['last'] <= (REST_FORGET_S if s['rest'] else BRIEF_LOSS_S)]


def _smaller(a, b):
    """a 的宽和高都不超过 b（允许 10% 的抖动）。"""
    return a[2] - a[0] <= 1.1 * (b[2] - b[0]) and a[3] - a[1] <= 1.1 * (b[3] - b[1])


class Segmenter:
    """把逐帧的“在哪一摞上作业”整理成段：补短间断、滤掉路过、丢掉过短的段。"""

    def __init__(self, tool, merge_gap_s, switch_s, min_action_s):
        self.tool, self.merge_gap, self.switch, self.min_action = tool, merge_gap_s, switch_s, min_action_s
        self.open, self.rival, self.previous, self.held = None, None, None, None

    def feed(self, t, stack):
        """送入一帧（stack 为摞 id，None 表示没有作业），返回因此结束的段。"""
        step = 0.0 if self.previous is None else min(t - self.previous, 1.0)
        self.previous, done = t, []
        if self.open and t - self.open['last'] > self.merge_gap:
            done += self.close()
        if self.held and t - self.held['last'] > self.merge_gap and not self.resumed():
            done += self.release()
        if stack is None:
            return done
        if self.open is None:
            self.open = self.begin(t, stack, step)
        elif stack == self.open['stack']:
            self.open['last'], self.open['evidence'], self.rival = t, self.open['evidence'] + step, None
        else:
            if self.rival is None or self.rival['stack'] != stack:
                self.rival = self.begin(t, stack, 0.0)
            else:
                self.rival['last'], self.rival['evidence'] = t, self.rival['evidence'] + step
            if self.rival['evidence'] >= self.switch:
                rival = self.rival
                done += self.close()
                self.open = rival
        return done

    def resumed(self):
        """留着的那一段是否已经在同一摞上接着做了（接上的部分还没结束，先不能交出）。"""
        return any(s and s['stack'] == self.held['stack'] and s['start'] - self.held['last'] <= self.merge_gap
                   for s in (self.open, self.rival))

    @staticmethod
    def begin(t, stack, evidence):
        """新开一段的状态。"""
        return {'stack': stack, 'start': t, 'last': t, 'evidence': evidence}

    def close(self):
        """结束当前段：太短的丢弃，够长的先留着——中间只隔了个短暂误判时，能和后面同一摞的段接上。

        返回因此确定下来的上一段（0 或 1 段）。
        """
        segment, self.open, self.rival = self.open, None, None
        if segment is None or segment['last'] - segment['start'] < self.min_action:
            return []
        held = self.held
        if held and held['stack'] == segment['stack'] and segment['start'] - held['last'] <= self.merge_gap:
            held.update(last=segment['last'], evidence=held['evidence'] + segment['evidence'])
            return []
        done, self.held = self.release(), segment
        return done

    def release(self):
        """交出留着的那一段（0 或 1 段）。"""
        held, self.held = self.held, None
        return [] if held is None else [{'tool': self.tool, 'stack': held['stack'], 'start_s': held['start'],
                                         'end_s': held['last'], 'evidence_s': round(held['evidence'], 3)}]

    def finish(self):
        """没有后续帧了：结束并交出所有段。"""
        return self.close() + self.release()

    def ongoing(self):
        """还没交出的段，不改变状态：留着待接的一段照常给出；正在做的一段够长才给，标 open=True。"""
        out, held, current = [], self.held, self.open
        joined = held and current and held['stack'] == current['stack'] \
            and current['start'] - held['last'] <= self.merge_gap
        if held and not joined:
            out.append((held['start'], held, False))
        if current and (joined or current['last'] - current['start'] >= self.min_action):
            out.append((held['start'] if joined else current['start'], current, True))
        return [{'tool': self.tool, 'stack': s['stack'], 'start_s': start, 'end_s': s['last'],
                 'evidence_s': round(s['evidence'], 3), 'open': is_open} for start, s, is_open in out]


class ToolActions:
    """逐帧识别多种工具的作业段；线程不安全，由采样线程独占使用。

    tools: {工具名: {'mode': 'moving'|'near', 可选的单项参数}}；frame_width: 画面宽（像素），比例参数据此换算；
    settings: 覆盖 ACTION_DEFAULTS 的公共参数。未知的口径或参数抛 ValueError。
    unseen 累积“在手但没看清”的时段 {tool, start_s, end_s}：前后都看到工具在手里，中间没检出。
    扳手卡在接头上贴着箱体时常这样，说明可能在作业，但不知道是哪一摞，只能当疑似。
    sights 累积已定论的逐帧所见 {t, tool, stack, box, main}：手里的工具（main=False 为辅助物）贴着哪一摞；
    挑关键帧用，与成段用的是同一次判断。调用方取走后自行清空。
    """

    def __init__(self, tools, frame_width, settings=None):
        self.tools, self.unseen, self.sights = {}, [], []
        for name, spec in tools.items():
            if spec.get('mode') not in MODES:
                raise ValueError(f'工具 {name} 的 mode 须是 {MODES} 之一')
            own = {k: v for k, v in spec.items() if k != 'mode'}
            unknown = (set(own) | set(settings or {})) - set(ACTION_DEFAULTS)
            if unknown:
                raise ValueError(f'工具 {name} 含未知参数：{sorted(unknown)}')
            p = {**ACTION_DEFAULTS, **(settings or {}), **own}
            self.tools[name] = {
                'mode': spec['mode'], 'reach': p['reachRatio'] * frame_width, 'wait': p['restS'],
                'rest': RestSpots(p['restRadiusRatio'] * frame_width, p['restS']), 'waiting': deque(),
                'support': p['supportS'], 'main_seen': None, 'held_at': None,
                'segments': Segmenter(name, p['mergeGapS'], p['switchS'], p['minActionS'])}

    def update(self, t, boxes, stacks, support=None):
        """推进到时刻 t，返回刚结束的作业段。

        boxes: {工具名: [框]}；stacks: StackTracker.current() 的结果；support: {工具名: [辅助物框]}，可不给。
        """
        done = []
        for name, tool in self.tools.items():
            seen = []
            for box in boxes.get(name, []):
                spot = tool['rest'].visit(t, box) if tool['mode'] == 'moving' else None
                locate = stack_worked_on if tool['mode'] == 'moving' else stack_beside
                seen.append((spot, locate(box, stacks, tool['reach']), box, True))
            tool['rest'].tick(t)
            if any(stack is not None and not (spot and spot['rest']) for spot, stack, _, _ in seen):
                tool['main_seen'] = t
            if tool['main_seen'] is not None and t - tool['main_seen'] <= tool['support']:
                seen += [(None, stack_beside(b, stacks, tool['reach']), b, False) for b in (support or {}).get(name, [])]
            tool['waiting'].append((t, seen))
            while tool['waiting'] and t - tool['waiting'][0][0] >= (tool['wait'] if tool['mode'] == 'moving' else 0):
                done += self.settle(tool, *tool['waiting'].popleft())
        return done

    def settle(self, tool, t, seen):
        """已经等够静置判断所需的时间：定下这一帧在哪一摞上作业，送去成段。

        同一帧有多个有效工具框（如漆罐和笔）时，取框面积最小的那个——小工具离作业点更近。
        """
        if tool['mode'] == 'moving' and any(not spot['rest'] for spot, _, _, _ in seen if spot):
            if tool['held_at'] is not None and UNSEEN_S[0] <= t - tool['held_at'] <= UNSEEN_S[1]:
                self.unseen.append({'tool': tool['segments'].tool, 'start_s': tool['held_at'], 'end_s': t})
            tool['held_at'] = t
        near = [(stack, b, main) for spot, stack, b, main in seen if stack is not None and not (spot and spot['rest'])]
        self.sights += [{'t': t, 'tool': tool['segments'].tool, 'stack': stack, 'box': b, 'main': main}
                        for stack, b, main in near]
        active = [(area(b), stack) for stack, b, _ in near]
        return tool['segments'].feed(t, min(active)[1] if active else None)

    def flush(self):
        """视频结束或一批结束时调用：处理完等待中的帧并结束所有未完的段。"""
        done = []
        for tool in self.tools.values():
            while tool['waiting']:
                done += self.settle(tool, *tool['waiting'].popleft())
            done += tool['segments'].finish()
        return done

    def ongoing(self):
        """还没结束的作业段（后面还有画面时用，不改变状态）；还在等静置判断的几秒先不算。"""
        return [s for tool in self.tools.values() for s in tool['segments'].ongoing()]
