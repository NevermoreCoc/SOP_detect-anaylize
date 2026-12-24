"""PC 与 Orin 之间的 HTTP 传输层；这里只传数据，不做识别或判定。

职责与位置：edge/reporting/uplink.py 的所有上报都经过这个函数，是本仓库唯一的出网通道。
边界：不重试、不排队、不懂业务——重试与队列在上报模块；这里只把一次请求发出并统一报错。
报错口径统一成 ValueError：调用方（上报线程）只需捕一类异常即可决定是否退避重试，
不用区分 HTTP 状态码、超时还是 DNS 失败；确实要看状态码时用它的子类 HttpStatusError。
"""
import json
import urllib.error
import urllib.request


class HttpStatusError(ValueError):
    """接口返回了非 2xx；status 是状态码，供调用方区分“接口不存在”和暂时性故障。"""

    def __init__(self, status, message):
        super().__init__(f'边缘接口返回 {status}：{message}')
        self.status = status


def post(url, *, token=None, payload=None, body=None, content_type=None, timeout=10):
    """发一个 POST 请求并把响应解析成 JSON。

    参数：url 目标地址（必须 http:// 或 https://）；token Bearer 令牌，给了就带 Authorization；
    payload JSON 对象（自动序列化成 UTF-8 JSON 并设 Content-Type）；body 原始字节，
    用于发图片等；content_type 供 body 使用；timeout 秒。
    返回：响应体解析出的字典；响应为空时返回 {}。
    异常：地址协议不对、payload 与 body 同时给、接口返回非 2xx、网络不可达或超时，
    都抛 ValueError（带原始状态码或原因，便于看板展示与排查）。
    """
    if not str(url).startswith(('http://', 'https://')):
        raise ValueError('边缘通信地址必须以 http:// 或 https:// 开头')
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
        raw = error.read().decode('utf-8', errors='replace')
        try:
            message = json.loads(raw).get('error', raw)
        except (json.JSONDecodeError, AttributeError):
            message = raw
        raise HttpStatusError(error.code, message) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ValueError(f'边缘接口不可达：{getattr(error, "reason", error)}') from error
    return json.loads(raw.decode('utf-8')) if raw else {}
