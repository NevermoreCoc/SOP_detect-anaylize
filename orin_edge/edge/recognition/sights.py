"""逐帧所见的评级与打分：哪一帧最能说明“工具正在这一摞上作业”，供挑关键帧用。

职责：工具动作识别已经定好每一帧手里的工具贴着哪一摞；这里补上当时的摞位置与检测可信度，分成几个级别，
再给同级别的帧打分（工具停在作业点上、贴得近、检测可信的分高，路过或挥动的分低）。
输入输出：入参是 ToolActions.sights 与同一帧的检测；出参是带 level 的所见，以及分数。
边界：只看位置不看图像内容，不判断工序做没做、合不合格，分数也不送内核。
"""
import bisect
import math

from edge.recognition.stacks import center, overlap_share
from edge.recognition.tool_actions import ACTION_DEFAULTS, box_gap

# 级别从好到差；说明为空的才是正常关键帧，其余要在图上写明
NOTES = {'ok': '', 'partial': '未拍到漆笔', 'dip': '仅拍到蘸漆', 'blocked': '目标被遮挡', 'none': '未拍到工具'}
RANK = {'ok': 40, 'partial': 30, 'dip': 20, 'blocked': 10, 'none': 0}   # 级差大于其余各项之和，级别永远优先
# 开发默认值（按 2026-12-19 四段现场录像取定，未经验收）
DIP_SHARE = 0.2       # 漆笔框有这么大比例与漆罐重叠，算在蘸漆
STEADY_S = 1.0        # 看前后这么久，工具有没有停在原地
STEADY_RATIO = 0.05   # 工具中心移动不超过画面宽度的这个比例，算停住


def grade(raw, frames, config):
    """给刚定论的所见评级，返回 [{t, tool, stack, box, name, confidence, stackBox, gap, level}]，时间顺序不变。

    raw: ToolActions.sights；frames: {t: (各摞, 检测列表)}；config: 绑定的 toolActions 段。
    同一帧同一工具在同一摞上只留最能说明问题的一个。配了辅助物的工具（漆罐配漆笔）以辅助物为准：
    笔贴着油箱才算正在作业，笔在罐口是蘸漆，只有罐在旁边算没拍到。
    """
    best, order = {}, []
    for s in raw:
        stacks, detections = frames[s['t']]
        stack = next(k for k in stacks if k['id'] == s['stack'])
        name, confidence = next((n, c) for n, c, b in detections if b == s['box'])
        spec = config['tools'][s['tool']]
        level = 'ok'
        if spec.get('supportClasses'):
            cans = [b for n, _, b in detections if n in spec['classes']]
            level = 'partial' if s['main'] else 'dip' if any(overlap_share(s['box'], b) >= DIP_SHARE for b in cans) else 'ok'
        if not stack['visible']:
            level = 'blocked'
        found = {**{k: s[k] for k in ('t', 'tool', 'stack', 'box')}, 'name': name, 'confidence': confidence,
                 'stackBox': stack['box'], 'gap': box_gap(s['box'], stack['box']) / config['frameWidth'], 'level': level}
        key = (s['t'], s['tool'], s['stack'])
        if key not in best:
            order.append(key)
        if key not in best or (RANK[level], confidence) > (RANK[best[key]['level']], best[key]['confidence']):
            best[key] = found
    return [best[key] for key in order]


def score(group, i, frame_width):
    """第 i 帧所见的分数，越高越像“正在作业”。group: 同一工具、同一摞的所见，按时间排好。

    停住的程度按前后 STEADY_S 秒内同样级别、位置没变的时长算，与采样快慢无关。
    """
    s, times = group[i], [x['t'] for x in group[max(0, i - 60):i + 60]]
    base = max(0, i - 60)
    a, b = base + bisect.bisect_left(times, s['t'] - STEADY_S), base + bisect.bisect_right(times, s['t'] + STEADY_S)
    near = [x['t'] for x in group[a:b] if x['level'] == s['level']
            and math.dist(center(x['box']), center(s['box'])) <= STEADY_RATIO * frame_width]
    steady = (near[-1] - near[0]) / (2 * STEADY_S)
    return RANK[s['level']] + 2 * steady + s['confidence'] - s['gap'] / ACTION_DEFAULTS['reachRatio'] / 2
