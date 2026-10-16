"""Hand facts from MediaPipe landmarks: grip point, pen-holding hand, pen tail/tip ends.

Pure geometry; no cv2/mediapipe import. MediaPipe left/right labels are not
used (they look swapped on these unmirrored videos): the holding hand is the
one whose grip point is nearest the pen box.
"""
import math

WRIST, THUMB_TIP, INDEX_TIP = 0, 4, 8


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


def frame_hands(record, width, height):
    """Pixel landmarks for each detected hand in one saved landmark record."""
    return [[(x * width, y * height) for x, y in hand['landmarks']] for hand in record.get('hands', [])]
