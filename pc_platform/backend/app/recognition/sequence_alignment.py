"""Align recognized completions to a recipe's standard sequence (pure; no vision).

Recognition reports every check on its own, so one operator action can make
several checks fire, and one check can fire many times. Given the recipe's
standard order of completions (check ids, repeats allowed), pick the subset
of recognized completions that best fits that order: a monotone alignment
like edit distance or DTW, after the event-template matching in "工业视觉
踩坑实录（十三）" and the standard-video registration of Dahua and Hikvision.

Each item scores by how long its evidence lasted (capped), minus a fixed cost
per accepted completion, so brief flickers never pay for themselves. Skipping
a step in the sequence costs nothing: a missed step stays missed and the
kernel reports it, rather than the alignment inventing one. Items left out
are not deleted by this module; the caller decides what to do with them.
"""

MAX_SCORE_S = 5.0     # evidence longer than this counts no more
MATCH_COST_S = 0.5    # an accepted completion must last longer than this to be worth it


def item_score(duration_s):
    return min(max(duration_s, 0.0), MAX_SCORE_S) - MATCH_COST_S


def align(items, sequence):
    """Indices of the items chosen, in time order.

    items: [(check, completion_time_s, evidence_duration_s)]; sequence: [check].
    Items are taken in completion order and matched to sequence slots of the
    same check without crossing.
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
            if i < n and here > best[i + 1][j]:          # leave this item out
                best[i + 1][j], back[i + 1][j] = here, (i, j, False)
            if j < m and here > best[i][j + 1]:          # this step was not seen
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
