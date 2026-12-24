"""关键帧挑选规则：节点键、文件名，以及从内存环里给一步挑哪一帧。

轮进行中的实时上传与轮结束时的落盘都用这一份规则，两边挑出的图才对得上。
边界：只看时间，不看画面内容，不导入 cv2；哪些步骤该有关键帧由调用方按内核结果决定。
"""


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
