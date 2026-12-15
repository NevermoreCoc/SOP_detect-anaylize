"""模型下发：把 PC 训练好的 .pt 送到工位的 Orin，在板卡上导出 TensorRT engine。

设计.md 4.1 第 2 条：PC 只下发 `.pt` 与模型配置，engine 必须由 Orin 按本机 TensorRT
版本生成，不能从别的机器拷。下发前算 sha256 一起送过去，Orin 会核对它与工位绑定里
登记的指纹是否一致（先下发引用该权重的绑定版本，再下发权重）。
"""
import base64
import hashlib
from pathlib import Path
from urllib.parse import quote

from app.models import registry as model_registry
from app.protocol import get, post

MAX_WEIGHT_BYTES = 512 * 1024 * 1024


def resolve(model_root, path):
    """把一个模型路径（相对 model_root 或绝对路径）解析成实际存在的 .pt 文件。"""
    path = str(path or '').strip()
    if not path:
        raise ValueError('请选择要下发的模型权重')
    found = Path(path)
    found = found if found.is_absolute() else Path(model_root) / found
    if found.suffix != '.pt' or not found.is_file():
        raise ValueError(f'找不到 .pt 权重：{path}')
    if found.stat().st_size > MAX_WEIGHT_BYTES:
        raise ValueError('权重文件超过 512 MB，不适合走 HTTP 下发')
    return found


def payload(weights, by, note=None):
    """读权重、算指纹、转 base64；字段与 Orin 的 `models.receive()` 一致。"""
    by = str(by or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    data = weights.read_bytes()
    return {'filename': weights.name, 'sha256': hashlib.sha256(data).hexdigest(),
            'contentBase64': base64.b64encode(data).decode('ascii'), 'by': by,
            'note': str(note or '').strip() or None}


def dispatch(model_root, edges, station_id, data, token=None, poster=None, timeout=300):
    """下发权重；Orin 收到后在后台导出 engine，进度用 `conversion()` 查。"""
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写，或用 --edge {station_id}=http://主机:端口')
    weights = resolve(model_root, data.get('weights') or data.get('path'))
    body = payload(weights, data.get('by'), data.get('note'))
    result = (poster or post)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/models',
                              token=token, payload=body, timeout=timeout)
    return {'sha256': body['sha256'], 'filename': body['filename'], 'edge': result}


def conversion(edges, station_id, token=None, fetch=None, timeout=15):
    """查询该工位最近一次模型转换的状态（queued／running／done／partial／failed）。"""
    base = (edges or {}).get(station_id)
    if not base:
        raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写')
    return (fetch or get)(f'{base}/api/edge/stations/{quote(station_id, safe="")}/models/conversion',
                          token=token, timeout=timeout)


def candidates(configs, model_root):
    """PC 上可下发的权重清单（与模型页同一个扫描结果）。"""
    return [m for m in model_registry.scan(Path(configs), Path(model_root)) if m.get('exists')]
