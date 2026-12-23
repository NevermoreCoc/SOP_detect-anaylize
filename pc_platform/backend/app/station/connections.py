"""PC 到 Orin 工位与看板的连接配置、试连和配置推送。

页面保存的地址优先于启动参数；配置分别保存在 platform_data/edges.json 和
platform_data/board.json（均不入库），只存地址，不存相机账号与密码。
"""
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from app import protocol

URL = re.compile(r'https?://[^\s/]+(:\d+)?(/[^\s]*)?')


def normalize_edge(url):
    """校验并规整一个 Orin 地址：必须是 http(s)://主机[:端口]，去尾部斜杠。"""
    url = str(url or '').strip().rstrip('/')
    if not url:
        raise ValueError('请填写 Orin 地址，例如 http://192.168.1.20:8780')
    if not URL.fullmatch(url):
        raise ValueError('Orin 地址必须是 http:// 或 https:// 开头的主机地址')
    if url.endswith('/api') or '/api/' in url:
        raise ValueError('Orin 地址只填到端口，不要带 /api 路径')
    return url


def normalize_board(url):
    """校验并规整看板地址：必须是 http(s)://主机[:端口]，去尾部斜杠。"""
    url = str(url or '').strip().rstrip('/')
    if not url:
        raise ValueError('请填写看板地址，例如 http://192.168.1.10:8766')
    if not URL.fullmatch(url):
        raise ValueError('看板地址必须是 http:// 或 https:// 开头的主机地址')
    if url.endswith('/api') or '/api/' in url:
        raise ValueError('看板地址只填到端口，不要带 /api 路径')
    return url


def _read(path):
    if not path.exists():
        return {}
    try:
        data = path.read_text(encoding='utf-8')
        data = json.loads(data)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


class EdgeSettings:
    """每个工位一个 Orin 地址；保存过的覆盖启动参数。"""

    def __init__(self, path, defaults=None):
        self.path = Path(path)
        self.defaults = {k: normalize_edge(v) for k, v in (defaults or {}).items()}
        self.lock = threading.RLock()

    def saved(self):
        return _read(self.path)

    def get(self, station_id):
        """生效地址：页面保存的覆盖启动参数。"""
        return _read(self.path).get(station_id) or self.defaults.get(station_id)

    def source(self, station_id):
        if station_id in _read(self.path):
            return '页面配置'
        if station_id in self.defaults:
            return '启动参数'
        return None

    def view(self, station_id):
        return {'url': self.get(station_id), 'source': self.source(station_id)}

    def require(self, station_id):
        found = self.get(station_id)
        if not found:
            raise ValueError(f'工位 {station_id} 还没有配置 Orin 地址，可在“工位、工单与模型下发”页填写')
        return found

    def set(self, station_id, url):
        if not station_id or any(c in station_id for c in '/\\.'):
            raise ValueError('无效的工位标识')
        address = normalize_edge(url)
        with self.lock:
            data = _read(self.path)
            data[station_id] = address
            _write(self.path, data)
        return address

    def clear(self, station_id):
        with self.lock:
            data = _read(self.path)
            data.pop(station_id, None)
            _write(self.path, data)
        return self.defaults.get(station_id)

    def station_ids(self):
        return sorted(set(_read(self.path)) | set(self.defaults))


class BoardSettings:
    """全局一个看板地址；页面上保存的覆盖启动参数。"""

    def __init__(self, path, default=None):
        self.path = Path(path)
        self.default = normalize_board(default) if default else None
        self.lock = threading.RLock()

    def get(self):
        """生效的地址：页面保存的优先于启动参数。"""
        return _read(self.path).get('url') or self.default

    def source(self):
        if _read(self.path).get('url'):
            return '页面配置'
        if self.default:
            return '启动参数'
        return None

    def view(self):
        return {'url': self.get(), 'source': self.source()}

    def set(self, url):
        address = normalize_board(url)
        with self.lock:
            _write(self.path, {'url': address})
        return address

    def clear(self):
        with self.lock:
            _write(self.path, {})
        return self.default


def probe(url, station_id, token=None, fetch=None, timeout=5):
    """只读试连 Orin，返回地址、服务和工位状态；连接失败也返回结果。"""
    try:
        address = normalize_edge(url)
    except ValueError as error:
        return {'ok': False, 'url': url, 'error': str(error)}
    started = time.monotonic()
    try:
        data = (fetch or protocol.get)(f'{address}/api/edge/stations', token=token, timeout=timeout)
    except ValueError as error:
        return {'ok': False, 'url': address, 'error': str(error)}
    latency = int((time.monotonic() - started) * 1000)
    found = data.get('stations') if isinstance(data, dict) else None
    if not isinstance(found, list):
        return {'ok': True, 'url': address, 'latencyMs': latency, 'hasStation': None,
                'message': '连上了，但返回的不是工位列表（该地址可能不是 Orin 端服务）'}
    station = next((s for s in found if s.get('id') == station_id), None)
    if station is None:
        return {'ok': True, 'url': address, 'latencyMs': latency, 'hasStation': False,
                'stations': [s.get('id') for s in found],
                'message': f'连接正常，但 Orin 上还没有工位 {station_id}；下发换型时会按模板自动创建'}
    return {'ok': True, 'url': address, 'latencyMs': latency, 'hasStation': True,
            'deploy': station.get('deploy'), 'errors': station.get('errors') or [],
            'message': '连接正常'}


def push(base, station_id, body, token=None, poster=None, timeout=30):
    """把一份下发内容送到看板；失败由调用方记录，不回滚已成功的 Orin 下发。"""
    return (poster or protocol.post)(f'{base}/api/board/stations/{quote(station_id, safe="")}/config',
                                     token=token, payload=body, timeout=timeout, label='看板')


def upload_video(base, sha, path, token=None, timeout=600, exists=None, uploader=None):
    """把离线录像复制到看板本机；看板已有同一指纹时跳过，看板端独立播放不依赖 PC / Orin。"""
    url = f'{base}/api/board/videos/{quote(str(sha), safe="")}'
    if (exists or protocol.exists)(url, token=token, label='看板'):
        return {'sha': sha, 'exists': True}
    return (uploader or protocol.post_file)(url, path, token=token, timeout=timeout, label='看板')


def upload_edge_video(base, sha, path, token=None, timeout=600, exists=None, uploader=None, source='', by=''):
    """把离线录像同步到 Orin 本机（同指纹跳过），让 Orin 回放识别能读到与看板相同的录像。"""
    url = f'{base}/api/edge/videos/{quote(str(sha), safe="")}'
    if (exists or protocol.exists)(url, token=token, label='Orin'):
        return {'sha': sha, 'exists': True}
    if source or by:
        from urllib.parse import urlencode
        url = f'{url}?{urlencode({"source": source, "by": by})}'
    return (uploader or protocol.post_file)(url, path, token=token, timeout=timeout, label='Orin')
