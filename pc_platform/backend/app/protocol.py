"""PC 与边缘端／看板之间的 HTTP 传输；这里只传数据，不做识别或判定。"""
import json
import urllib.error
import urllib.request
from pathlib import Path


def _check(url):
    if not str(url).startswith(('http://', 'https://')):
        raise ValueError('边缘通信地址必须以 http:// 或 https:// 开头')


def _reason(error):
    """把 Windows／urllib 的连接错误说成人能照做的提示。"""
    reason = getattr(error, 'reason', error)
    code = getattr(reason, 'errno', None) or getattr(error, 'errno', None)
    if code in (10061, 111):
        return '目标端口拒绝连接（边缘端服务没启动，或地址里的端口不对）'
    if code in (10060, 110):
        return '连接超时（检查地址与防火墙）'
    if code == 11001 or isinstance(error, urllib.error.URLError) and 'Name or service not known' in str(reason):
        return '解析不到这个主机名（检查地址是否写错）'
    return str(reason)


def _failure(error, url, label='边缘端'):
    return ValueError(f'连不上 {label} {url}：{_reason(error)}')


def get(url, *, token=None, timeout=10, label='边缘端'):
    """读边缘端的查询接口（例如模型转换进度）。"""
    _check(url)
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise _http_error(error, label) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise _failure(error, url, label) from error
    return json.loads(raw.decode('utf-8')) if raw else {}


def exists(url, *, token=None, timeout=5, label='看板'):
    """问对端某个资源是否已存在（HEAD）：存在返回 True，404 返回 False，其余错误照常抛出。"""
    _check(url)
    headers = {}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers, method='HEAD')
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise _http_error(error, label) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise _failure(error, url, label) from error


def post_file(url, path, *, token=None, timeout=600, label='看板'):
    """把本机文件流式上传到对端，避免大录像一次性读进内存。"""
    _check(url)
    path = path if hasattr(path, 'open') else Path(path)
    size = path.stat().st_size
    headers = {'Content-Type': 'application/octet-stream', 'Content-Length': str(size)}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    with path.open('rb') as handle:
        request = urllib.request.Request(url, data=handle, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise _http_error(error, label) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise _failure(error, url, label) from error
    return json.loads(raw.decode('utf-8')) if raw else {}


def post(url, *, token=None, payload=None, body=None, content_type=None, timeout=10, label='边缘端'):
    """把数据（换型配置、工单、权重）发给边缘端或看板。"""
    _check(url)
    if payload is not None and body is not None:
        raise ValueError('payload 与 body 只能提供一个')
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        content_type = 'application/json; charset=utf-8'
    body = body or b''
    headers = {'Content-Type': content_type or 'application/octet-stream'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, data=body, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise _http_error(error, label) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise _failure(error, url, label) from error
    return json.loads(raw.decode('utf-8')) if raw else {}


def delete(url, *, token=None, timeout=10, label='边缘端'):
    """删对端的一个资源（目前是边缘端模型库里的指纹）；非 2xx 抛 ValueError。"""
    _check(url)
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers, method='DELETE')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise _http_error(error, label) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise _failure(error, url, label) from error
    return json.loads(raw.decode('utf-8')) if raw else {}


def _http_error(error, label='边缘端'):
    """对端拒绝请求时，把它自己的错误报文原样带给页面。"""
    raw = error.read().decode('utf-8', errors='replace')
    try:
        message = json.loads(raw).get('error', raw)
    except (json.JSONDecodeError, AttributeError):
        message = raw
    return ValueError(f'{label}接口返回 {error.code}：{message}')
