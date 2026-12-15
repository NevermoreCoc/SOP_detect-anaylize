"""Hand facts from MediaPipe landmarks: grip point, pen-holding hand, pen tail/tip ends.

Pure geometry; no cv2/mediapipe import. MediaPipe left/right labels are not
used (they look swapped on these unmirrored videos): the holding hand is the
one whose grip point is nearest the pen box.
"""
import math

WRIST, THUMB_TIP, INDEX_TIP = 0, 4, 8
THUMB_MCP, INDEX_MCP, MIDDLE_MCP, RING_MCP, PINKY_MCP = 2, 5, 9, 13, 17
TIPS = (4, 8, 12, 16, 20)
PALM = (WRIST, INDEX_MCP, MIDDLE_MCP, RING_MCP, PINKY_MCP)
FINGER_PAIRS = ((8, 6), (12, 10), (16, 14), (20, 18))   # (tip, PIP joint) of index … little finger


def grip_point(landmarks):
    """Midpoint of thumb tip and index tip, in pixels. landmarks: 21 (x, y) pixel pairs."""
    (tx, ty), (ix, iy) = landmarks[THUMB_TIP], landmarks[INDEX_TIP]
    return ((tx + ix) / 2, (ty + iy) / 2)


def box_distance(point, box):
    """0 inside the box, else Euclidean distance to its border."""
    dx = max(box[0] - point[0], 0, point[0] - box[2])
    dy = max(box[1] - point[1], 0, point[1] - box[3])
    return math.hypot(dx, dy)


def holding_hand(pen_box, hands, max_distance_ratio):
    """Index of the hand gripping the pen, or None.

    max_distance_ratio: allowed grip-to-box distance relative to the pen box
    diagonal (a scale-free tolerance for the grip sitting just outside the box).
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
    """(tail, tip) of a pen inside its box: the tail is the corner nearest the grip.

    The pen lies along one diagonal of its box; the diagonal whose end is
    closest to the grip is taken, tip at its opposite end. A box cannot tell
    whether the tip is hidden (e.g. inside the can); that needs pen keypoints.
    """
    x0, y0, x1, y1 = pen_box
    diagonals = [((x0, y0), (x1, y1)), ((x1, y0), (x0, y1))]
    ends = [(a, b) for a, b in diagonals] + [(b, a) for a, b in diagonals]
    best = min((math.dist(tail, grip), tail, tip) for tail, tip in ends)
    return best[1], best[2]


def finger_curl(landmarks):
    """How closed the hand is: 0 open, towards 1 fully curled (fingertips at the palm centre).

    From MacTian/AI-SOP backend/inference/gesture_classifier.py `_compute_finger_curl`
    (commit 50df67b): per finger, how much closer the tip is to the palm centre than
    its PIP joint; the thumb compares its tip with its MCP joint. Averaged.
    """
    cx = sum(landmarks[i][0] for i in PALM) / len(PALM)
    cy = sum(landmarks[i][1] for i in PALM) / len(PALM)
    dist = lambda i: math.hypot(landmarks[i][0] - cx, landmarks[i][1] - cy)  # noqa: E731
    curls = [max(0.0, 1 - dist(tip) / dist(joint)) for tip, joint in FINGER_PAIRS + ((THUMB_TIP, THUMB_MCP),)
             if dist(joint) > 1e-6]
    return sum(curls) / len(curls) if curls else 0.0


def hand_pose_problem(landmarks):
    """Why these landmarks are probably not a hand (e.g. a face taken for one), or None when they look like a hand.

    From VisionInspectionSystem src/Modules/VisionInspection.Modules.SOP/Services/
    MediaPipeHandDetector.cs `ValidateHandPose` (commit c3121fe): points crowded
    together, fingertips too close to the wrist, or a near-square spread with the
    wrist inside it rather than at its edge. Pixel landmarks.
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
    """What the rules use of one hand: grip point, wrist, finger curl, and why it may not be a hand."""
    return {'grip': grip_point(landmarks), 'wrist': tuple(landmarks[WRIST]), 'curl': finger_curl(landmarks),
            'poseProblem': hand_pose_problem(landmarks)}


def frame_hands(record, width, height):
    """Pixel landmarks for each detected hand in one saved landmark record."""
    return [[(x * width, y * height) for x, y in hand['landmarks']] for hand in record.get('hands', [])]
