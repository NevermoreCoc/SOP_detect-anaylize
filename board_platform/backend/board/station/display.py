"""看板显示偏好：每个工位的实时画面旋转角度。

存 `platform_data/stations/<工位>/display.json`，只影响看板页面展示，不改 Orin 取流与识别。
相机装歪时在看板工位屏点“旋转画面”即可调整，角度持久化后所有打开该工位屏的页面共用。
"""
import json
from pathlib import Path

ROTATIONS = (0, 90, 180, 270)


def path_of(station_dir):
    return Path(station_dir) / 'display.json'


def load(station_dir):
    """读取工位显示偏好；文件不存在或内容损坏时退回不旋转。"""
    path = path_of(station_dir)
    if not path.exists():
        return {'rotation': 0}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'rotation': 0}
    rotation = data.get('rotation', 0) if isinstance(data, dict) else 0
    return {'rotation': rotation if type(rotation) is int and rotation in ROTATIONS else 0}


def save(station_dir, rotation):
    """保存画面旋转角度，只接受 0 / 90 / 180 / 270。"""
    if type(rotation) is not int or rotation not in ROTATIONS:
        raise ValueError(f'画面旋转角度只能是 {ROTATIONS} 之一')
    path = path_of(station_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps({'rotation': rotation}, ensure_ascii=False) + '\n')
    tmp.replace(path)
    return {'rotation': rotation}
