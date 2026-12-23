"""已登记的录像：指纹、文件位置与它来自哪个相机来源。

职责：按 sha256 找到登记条目并解析出文件路径；工位只能回放「来源属于自己绑定」的录像。
输入输出：输入是 sha256 或登记表路径；输出是登记条目 dict 与文件绝对路径。
边界：只读不写——登记本身在 PC 侧完成，Orin 只读 `config/pushed/video_registry.json`；也绝不改动原始视频文件。
"""
import hashlib
import json
from pathlib import Path

from edge.tools.paths import ROOT

REGISTRY = ROOT / 'config/pushed/video_registry.json'


def file_sha256(path):
    """文件内容的 sha256 十六进制摘要（分块读取，大文件也不会占满内存）。

    模型权重也用它校验：模型按 sha256 找文件，不按路径找。
    """
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def load_registry(path=REGISTRY):
    """读取录像登记表，返回 dict（含 schemaVersion 与 videos 列表）。

    异常：schemaVersion 不是 'sop.video_registry.v1' 时抛 ValueError。
    """
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('schemaVersion') != 'sop.video_registry.v1':
        raise ValueError('录像登记表格式不支持')
    return data


def find(sha, path=REGISTRY):
    """按 sha256 找登记条目；没有则返回 None。"""
    return next((v for v in load_registry(path)['videos'] if v['sha256'] == sha), None)


def video_file(entry, root=ROOT):
    """登记条目对应的视频文件路径：相对路径按 root 解析，绝对路径原样使用。"""
    if not entry:
        raise ValueError('录像未登记')
    location = Path(entry['path'])
    return location if location.is_absolute() else Path(root) / location
