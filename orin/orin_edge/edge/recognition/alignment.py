"""把识别到的完成事件对齐到工艺的标准顺序（纯逻辑，不涉及视觉）。

职责：识别是逐检查项独立报的，因此一个操作可能让多个检查项同时成立，一个检查项也可能报很多次。
给定工艺的标准完成顺序（检查项 id，允许重复）后，挑出一组与这个顺序最吻合的完成事件。
输入输出：入参是 items（检查项、完成时刻、证据时长）与 sequence（检查项 id 序列）；出参是被选中
items 的下标（按时间排序）。
算法：单调对齐（类似编辑距离／DTW，思路来自「工业视觉踩坑实录（十三）」的事件模板匹配，
以及大华、海康的标准视频配准）——items 按完成时刻排序后，与序列槽位按同检查项配对且不允许交叉。
得分：每项得分为它的证据时长（有上限）减去固定的采纳成本，因此一闪而过的事件永远赚不回成本。
关键约束：跳过序列里的某一步不扣分——漏掉的步骤就保持漏掉，由内核如实报「缺少步骤」，
对齐不会凭空补出一步；没被选中的事件也不由本模块删除，怎么处理由调用方决定。
"""

from edge.tools.settings import SETTINGS

MAX_SCORE_S = SETTINGS['recognition']['maxScoreS']   # 证据时长超过这个秒数就不再加分
MATCH_COST_S = SETTINGS['recognition']['matchCostS']  # 被采纳的一次完成至少要持续这么久才值得


def item_score(duration_s):
    """单条事件的得分：证据时长（裁到 [0, MAX_SCORE_S]）减去采纳成本 MATCH_COST_S。

    duration_s: 证据持续秒数。返回 float，可能为负（说明不值得采纳）。
    """
    return min(max(duration_s, 0.0), MAX_SCORE_S) - MATCH_COST_S


def align(items, sequence):
    """返回被选中的 items 下标（按时间顺序）。

    items: [(check, 完成时刻, 证据时长)]；sequence: [check]。
    做法：items 先按完成时刻排好序，再用动态规划在「事件 × 序列槽位」网格上取最大得分路径；
    每一步只有三种走法——不要这个事件（i+1, j）、认为序列这一步没被看到（i, j+1）、
    以及检查项相同时配对（i+1, j+1，允许同一检查项配对到多个槽位）。
    配对不允许交叉，因此结果天然是标准顺序的一个子序列。
    返回：下标列表；同样的输入（含并列）得到同样的结果。
    """
    order = sorted(range(len(items)), key=lambda i: (items[i][1], i))
    n, m = len(order), len(sequence)
    neg = float('-inf')
    best = [[neg] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    best[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            here = best[i][j]
            if here == neg:
                continue
            if i < n and here > best[i + 1][j]:          # 不要这个事件
                best[i + 1][j], back[i + 1][j] = here, (i, j, False)
            if j < m and here > best[i][j + 1]:          # 认为序列这一步没被看到
                best[i][j + 1], back[i][j + 1] = here, (i, j, False)
            if i < n and j < m and items[order[i]][0] == sequence[j]:
                value = here + item_score(items[order[i]][2])
                if value > best[i + 1][j + 1]:
                    best[i + 1][j + 1], back[i + 1][j + 1] = value, (i, j, True)
    chosen, i, j = [], n, m
    while back[i][j] is not None:
        pi, pj, matched = back[i][j]
        if matched:
            chosen.append(order[pi])
        i, j = pi, pj
    return sorted(chosen, key=lambda k: (items[k][1], k))
