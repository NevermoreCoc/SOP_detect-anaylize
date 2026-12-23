"""由 MediaPipe 关键点算出的手部事实：抓握点、持笔手、笔尾／笔头端点。

职责：纯几何计算，把 21 个归一化或像素关键点换算成规则真正要用的几个量。
输入输出：入参是关键点序列（像素或按帧尺寸换算后的坐标）与框；出参是坐标、索引或布尔／数值判断。
边界：本模块不 import mediapipe，也不 import cv2——这里只做数学。
原因：识别与回放只需要已存下来的关键点记录，把 mediapipe 的导入固定在真正调用它的
mediapipe_hands.py 里，才能在没装 mediapipe 的机器上跑判定、单测和报告。
不使用 MediaPipe 的左右标签（未镜像视频上它们是反的）：持笔手取抓握点离笔框最近的那只。
"""
import math

WRIST, THUMB_TIP, INDEX_TIP = 0, 4, 8
THUMB_MCP, INDEX_MCP, MIDDLE_MCP, RING_MCP, PINKY_MCP = 2, 5, 9, 13, 17
TIPS = (4, 8, 12, 16, 20)
PALM = (WRIST, INDEX_MCP, MIDDLE_MCP, RING_MCP, PINKY_MCP)
FINGER_PAIRS = ((8, 6), (12, 10), (16, 14), (20, 18))   # 食指…小指的 (指尖, PIP 关节) 关键点编号


def grip_point(landmarks):
    """抓握点：拇指尖与食指尖的中点。

    landmarks: 21 个 (x, y) 像素坐标；返回 (x, y)。
    """
    (tx, ty), (ix, iy) = landmarks[THUMB_TIP], landmarks[INDEX_TIP]
    return ((tx + ix) / 2, (ty + iy) / 2)


def box_distance(point, box):
    """点到框的距离：在框内为 0，否则为到框边的欧氏距离。box 为 [x0, y0, x1, y1]。"""
    dx = max(box[0] - point[0], 0, point[0] - box[2])
    dy = max(box[1] - point[1], 0, point[1] - box[3])
    return math.hypot(dx, dy)


def holding_hand(pen_box, hands, max_distance_ratio):
    """持笔手在 hands 里的下标，没有则 None。

    pen_box: 笔的框；hands: 每只手的 21 个像素关键点；max_distance_ratio: 允许的
    「抓握点到笔框」距离占笔框对角线的比例（与尺度无关的容差，容忍抓握点落在框外一点）。
    判定：取距离最小的那只；超过容差、或与第二名距离几乎相同（分不清）都返回 None。
    """
    if pen_box is None or not hands:
        return None
    diagonal = math.hypot(pen_box[2] - pen_box[0], pen_box[3] - pen_box[1])
    scored = sorted((box_distance(grip_point(h), pen_box), i) for i, h in enumerate(hands))
    distance, index = scored[0]
    if distance > max_distance_ratio * diagonal:
        return None
    if len(scored) > 1 and math.isclose(scored[1][0], distance):
        return None
    return index


def pen_ends(pen_box, grip):
    """框内一支笔的 (笔尾, 笔头)：笔尾取离抓握点最近的那个角。

    思路：笔沿它所在框的一条对角线摆放，四条有向对角线里取尾端距抓握点最近的那条，笔头在另一端。
    局限：只有框时无法判断笔头是否被挡住（例如已经伸进罐里），那需要笔的关键点。
    返回：(tail, tip) 两个 (x, y)。
    """
    x0, y0, x1, y1 = pen_box
    diagonals = [((x0, y0), (x1, y1)), ((x1, y0), (x0, y1))]
    ends = [(a, b) for a, b in diagonals] + [(b, a) for a, b in diagonals]
    best = min((math.dist(tail, grip), tail, tip) for tail, tip in ends)
    return best[1], best[2]


def finger_curl(landmarks):
    """手的握紧程度：0 为张开，趋向 1 为完全握拢（指尖贴到掌心）。

    思路（来自 MacTian/AI-SOP backend/inference/gesture_classifier.py `_compute_finger_curl`，
    commit 50df67b）：每根手指看指尖比它的 PIP 关节靠近掌心多少，拇指则比它的 MCP 关节；
    逐指取 [0, 1] 的比例后求平均。手掌中心取腕与四指 MCP 的形心。
    参数：landmarks 为 21 个 (x, y) 像素坐标。返回 float；没有可用手指时返回 0.0。
    """
    cx = sum(landmarks[i][0] for i in PALM) / len(PALM)
    cy = sum(landmarks[i][1] for i in PALM) / len(PALM)
    dist = lambda i: math.hypot(landmarks[i][0] - cx, landmarks[i][1] - cy)  # noqa: E731
    curls = [max(0.0, 1 - dist(tip) / dist(joint)) for tip, joint in FINGER_PAIRS + ((THUMB_TIP, THUMB_MCP),)
             if dist(joint) > 1e-6]
    return sum(curls) / len(curls) if curls else 0.0


def hand_pose_problem(landmarks):
    """判断这组关键点为什么不像一只手（例如把脸当成了手），像手时返回 None。

    思路（来自 VisionInspectionSystem src/Modules/VisionInspection.Modules.SOP/Services/
    MediaPipeHandDetector.cs `ValidateHandPose`，commit c3121fe）：三种可疑形态——
    关键点挤在一起（散布太小）、指尖离手腕太近、接近正方形且手腕落在内部而不是边上（更像人脸）。
    参数：landmarks 为 21 个像素坐标。返回可读原因字符串或 None。
    """
    xs, ys = [p[0] for p in landmarks], [p[1] for p in landmarks]
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    if width * height < 900:
        return '关键点挤在一起（散布面积不到 30×30 像素）'
    wrist = landmarks[WRIST]
    reach = max(math.dist(wrist, landmarks[t]) for t in TIPS)
    if reach < 0.18 * math.hypot(width, height):
        return '指尖离手腕太近'
    aspect = width / max(height, 1)
    edge = min(min(wrist[0] - min(xs), max(xs) - wrist[0]) / max(width, 1),
               min(wrist[1] - min(ys), max(ys) - wrist[1]) / max(height, 1))
    if 0.6 < aspect < 1.7 and edge > 0.25:
        return '接近正方形且手腕在内部，像人脸'
    return None


def hand_facts(landmarks):
    """规则用到的一只手的全部事实：抓握点、手腕、手指弯曲度，以及「可能不是手」的原因。

    返回：{'grip': (x, y), 'wrist': (x, y), 'curl': float, 'poseProblem': str|None}。
    参数 landmarks 为 21 个像素坐标。
    """
    return {'grip': grip_point(landmarks), 'wrist': tuple(landmarks[WRIST]), 'curl': finger_curl(landmarks),
            'poseProblem': hand_pose_problem(landmarks)}


def frame_hands(record, width, height):
    """一条已存的关键点记录里每只手的像素关键点。

    record: {'hands': [{'landmarks': [[x, y], …]}]}（归一化坐标）；width / height: 帧尺寸，用来还原像素。
    返回：[[(x, y), …], …]，每只手一组。
    """
    return [[(x * width, y * height) for x, y in hand['landmarks']] for hand in record.get('hands', [])]
