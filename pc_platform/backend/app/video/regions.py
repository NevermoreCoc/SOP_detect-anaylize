"""Polygon regions of interest in normalized image coordinates (no CV imports).

Regions describe station geometry (bins, fixtures, output area). They are used by
the rule-based recognizer and, optionally, as extra LSTM input features.
"""
import json
import math
from pathlib import Path

from app.project_config import FEATURE_VERSION

REGION_FEATURE_VERSION = 'wrist_region_v1'
HANDS = ('left', 'right')


def validate_regions(config, require_confirmed=True):
    if require_confirmed and config.get('confirmed') is not True:
        raise ValueError('区域定义尚未确认。先用 roi_preview.py 出图核对，再把 confirmed 改为 true。')
    regions = config.get('regions')
    if not isinstance(regions, list):
        raise ValueError('regions 必须是列表。')
    ids = set()
    for region in regions:
        region_id = region.get('id') if isinstance(region, dict) else None
        if not isinstance(region_id, str) or not region_id.strip() or not region_id.isascii() or region_id in ids:
            raise ValueError(f'每个区域需要唯一的英文 id（用于画图和规则引用），有问题的是: {region_id!r}')
        ids.add(region_id)
        polygon = region.get('polygon')
        if not isinstance(polygon, list) or len(polygon) < 3:
            raise ValueError(f'区域 {region_id}: polygon 至少需要 3 个点')
        for point in polygon:
            if (not isinstance(point, list) or len(point) != 2
                    or not all(isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v <= 1 for v in point)):
                raise ValueError(f'区域 {region_id}: 每个点写成 [x, y]，取值 0–1（相对画面宽高）')
        if polygon_area(polygon) < 1e-6:
            raise ValueError(f'区域 {region_id}: 面积为零')
    return regions


def load_regions(path, require_confirmed=True):
    config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    validate_regions(config, require_confirmed)
    return config


def polygon_area(polygon):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1]))) / 2


def point_in_polygon(x, y, polygon):
    """Even-odd ray casting; works for concave polygons."""
    inside = False
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def regions_containing(x, y, regions):
    return frozenset(region['id'] for region in regions if point_in_polygon(x, y, region['polygon']))


def _number(value):
    return None if value is None or value == '' else float(value)


def wrist(row, hand):
    """(x, y) of a detected wrist, or None when that hand was not detected."""
    if not int(row.get(f'{hand}_present') or 0):
        return None
    x, y = _number(row.get(f'{hand}_wrist_x')), _number(row.get(f'{hand}_wrist_y'))
    return None if x is None or y is None else (x, y)


def hand_regions(row, regions):
    """{hand: frozenset of region ids, or None when the hand is not detected}."""
    result = {}
    for hand in HANDS:
        point = wrist(row, hand)
        result[hand] = None if point is None else regions_containing(*point, regions)
    return result


def region_feature_names(regions):
    """Empty without regions, so a no-region model keeps the plain 126-value input."""
    if not regions:
        return []
    names = []
    for hand in HANDS:
        names += [f'{hand}_present', f'{hand}_wrist_x', f'{hand}_wrist_y']
        names += [f'{hand}_in_{region["id"]}' for region in regions]
    return names


def region_features(row, regions):
    """Per hand: present flag, absolute wrist x/y, one flag per region. Absent hand -> zeros."""
    if not regions:
        return []
    values = []
    for hand in HANDS:
        point = wrist(row, hand)
        if point is None:
            values += [0.0] * (3 + len(regions))
            continue
        inside = regions_containing(*point, regions)
        values += [1.0, point[0], point[1]] + [float(region['id'] in inside) for region in regions]
    return values


def model_feature_version(regions):
    """Version string stored in the model; region features change the input contract."""
    return f'{FEATURE_VERSION}+{REGION_FEATURE_VERSION}' if regions else FEATURE_VERSION


def to_pixels(polygon, width, height):
    return [(int(round(x * (width - 1))), int(round(y * (height - 1)))) for x, y in polygon]
