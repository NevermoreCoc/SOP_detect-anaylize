"""关键帧挑选规则：节点键、文件名，以及从内存环里给一步挑哪一帧。

轮进行中的实时上传与轮结束时的落盘都用这一份规则，两边挑出的图才对得上。
两种挑法：整批作业（绑定有 toolActions 段）用 choose，挑工具正在目标摞上作业、停得稳、看得清的一帧；
其余工艺没有逐帧所见，仍用 pick 取观察中点。
边界：不看图像内容，不导入 cv2；哪些步骤该有关键帧由调用方按内核结果决定。
"""
import bisect

from edge.recognition.sights import RANK, score

BUCKET_S = 5.0   # 回看窗口以外的画面，每个工具每一摞每隔这么久只留最好的一张，控制内存
EPS = 1e-6


def node_key(node):
    """节点键：有目标时为 check@target，否则为 check。"""
    return f"{node['check']}@{node['target']}" if node.get('target') else node['check']


def file_name(key):
    """节点键对应的文件名；文件名里不能带 @，用双下划线分隔检查项与目标。"""
    return f"{key.replace('@', '__')}.jpg"


def pick(ring, first):
    """取离该步首个观察中点最近的一帧，返回 (帧时间, JPEG)；没有合适的帧时返回 None。

    参数：ring 关键帧环，每项为 (流内秒数, JPEG)；first 该步的首个观察。
    距离阈值取 max(5.0, 该观察时长)：差太远的帧不能当证据，宁可没有关键帧，也不拿无关画面凑数。
    """
    if not ring:
        return None
    mid = (first['start_s'] + first['end_s']) / 2
    t, data = min(ring, key=lambda item: abs(item[0] - mid))
    return None if abs(t - mid) > max(5.0, first['end_s'] - first['start_s']) else (t, data)


def choose(ring, groups, spans, frame_width):
    """整批作业：在这一步的所有作业段里挑最能说明“正在作业”的一帧。

    参数：ring 关键帧环；groups BatchObserver.sights 给出的所见分组；spans 这一步的全部观察；frame_width 画面宽。
    返回 {'t', 'data', 'level', 'score', 'sight'}；分数相同取早的。所见的帧都不在环里时退回离首个观察中点
    最近的一帧，级别记 none（图上会写明未拍到工具）；一帧合适的都没有时返回 None。
    """
    if not spans:
        return None
    images, best = {round(t, 3): (t, data) for t, data in ring}, None
    for group in groups:
        times = [s['t'] for s in group]
        for span in spans:
            for i in range(bisect.bisect_left(times, span['start_s'] - EPS), bisect.bisect_right(times, span['end_s'] + EPS)):
                if round(times[i], 3) not in images:
                    continue
                value = score(group, i, frame_width)
                if best is None or (value, -times[i]) > (best['score'], -best['t']):
                    t, data = images[round(times[i], 3)]
                    best = {'t': t, 'data': data, 'level': group[i]['level'], 'score': value, 'sight': group[i]}
    if best:
        return best
    picked = pick(ring, spans[0])
    return picked and {'t': picked[0], 'data': picked[1], 'level': 'none', 'score': float(RANK['none']), 'sight': None}


def worth_keeping(times, groups, start_s, end_s, frame_width):
    """[start_s, end_s) 里值得留下的帧时刻集合：每组所见每 BUCKET_S 秒留分数最高的一帧，其余可以丢。

    times: 环里有图的时刻。整批作业一做几十分钟，大图全留着太占内存。
    """
    have, best = {round(t, 3): t for t in times}, {}
    for n, group in enumerate(groups):
        seen = [s['t'] for s in group]
        for i in range(bisect.bisect_left(seen, start_s), bisect.bisect_left(seen, end_s)):
            if round(seen[i], 3) in have:
                key, value = (n, int(seen[i] // BUCKET_S)), score(group, i, frame_width)
                if key not in best or value > best[key][0]:
                    best[key] = (value, have[round(seen[i], 3)])
    return {t for _, t in best.values()}
