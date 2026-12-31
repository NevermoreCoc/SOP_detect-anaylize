"""模型库下发：把 PC 上的 .pt 传到边缘端的独立模型库并跟踪转换状态，不绑定任何工位。

职责与位置：模型页上传权重后调用 dispatch 送到选定的边缘端；边缘端在本机把权重导出成
TensorRT engine，并把状态记在它的模型库上，refresh 读回这些状态。记录写在
`platform_data/model_dispatch.json`，只用于显示“哪个边缘端上转好了”，不参与工位绑定，
也不参与版本下发——对象用哪个模型在“对象与工位”里选。
边界：只传权重与查询状态；不写工位配置、不发版本、不改已发布绑定。
"""
import base64
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.protocol import get, post

MAX_WEIGHT_BYTES = 512 * 1024 * 1024
FILE = 'model_dispatch.json'
LIST = threading.RLock()


def record_path(root):
    """转换状态记录文件：跟着平台数据目录走，测试可换成临时目录。"""
    return Path(root) / FILE


def _read(root):
    path = record_path(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(root, data):
    path = record_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def resolve(model_root, path):
    """把一个模型路径（相对 model_root 或绝对路径）解析成实际存在的 .pt 文件。"""
    path = str(path or '').strip()
    if not path:
        raise ValueError('请选择要上传或下发的模型权重')
    found = Path(path)
    found = found if found.is_absolute() else Path(model_root) / found
    if found.suffix != '.pt' or not found.is_file():
        raise ValueError(f'找不到 .pt 权重：{path}')
    if found.stat().st_size > MAX_WEIGHT_BYTES:
        raise ValueError('权重文件超过 512 MB，不适合走 HTTP 传输')
    return found


def payload(weights, by, note=None, task=None, imgsz=None, name=''):
    """读权重、算指纹、转 base64；字段与边缘端的模型库接收接口一致。"""
    by = str(by or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    data = weights.read_bytes()
    body = {'filename': weights.name, 'sha256': hashlib.sha256(data).hexdigest(),
            'contentBase64': base64.b64encode(data).decode('ascii'), 'by': by}
    onnx = weights.with_suffix('.onnx')      # 可选：与 .pt 同目录同基名的 onnx 一起送到边缘端
    if onnx.is_file():
        body['onnxBase64'] = base64.b64encode(onnx.read_bytes()).decode('ascii')
    if name:
        body['name'] = str(name).strip()
    if note:
        body['note'] = str(note).strip()
    if task:
        body['task'] = str(task)
    if imgsz:
        body['imgsz'] = int(imgsz)
    return body


def record(sha, root, path='', name='', url='', model=None):
    """写一条转换状态：按指纹记，每个边缘端地址一条，后到的覆盖同地址的旧状态。"""
    with LIST:
        data = _read(root)
        entry = data.setdefault(sha, {'sha256': sha, 'path': path, 'name': name, 'targets': {}})
        if path:
            entry['path'] = path
        if name:
            entry['name'] = name
        if url and isinstance(model, dict):
            entry['targets'][url] = {
                'edge': url, 'state': model.get('state'), 'error': model.get('error'),
                'filename': model.get('filename'), 'task': model.get('task'), 'kind': model.get('kind'),
                'imgsz': model.get('imgsz'), 'receivedAt': model.get('receivedAt'),
                'manual': bool(model.get('manual')), 'files': model.get('files') or {},
                'onnx': model.get('onnx') or '',
                'engines': [{'imgsz': e.get('imgsz'), 'engine': e.get('engine')}
                            for e in model.get('engines') or [] if isinstance(e, dict)],
            }
        _write(root, data)
        return entry


def dispatch(model_root, root, url, weights_path, by, note='', task='', imgsz=None,
             token=None, poster=None, timeout=300, name=''):
    """把一份权重送到边缘端的独立模型库，开始在本机转 engine；返回回执与记录。

    参数：model_root 模型根；root 平台数据目录（写转换状态）；url 目标边缘端地址（只本次使用）；
    weights_path 权重路径；by 操作人；note 说明；task 权重任务类型（detect/pose，空则边缘端自己判断）；
    imgsz 目标输入尺寸；token 边缘端访问令牌；poster 发送函数（测试注入）；timeout 传输超时；
    name 模型显示名（边缘端模型库里用它的目录名，空则用文件名）。
    返回：{'sha256', 'filename', 'edge', 'model': 边缘端回的模型库记录}。
    异常：地址或权重不合法、填错操作人、连不上边缘端或边缘端拒收时抛 ValueError。
    """
    from app.station.connections import normalize_edge
    base = normalize_edge(url)
    weights = resolve(model_root, weights_path)
    body = payload(weights, by, note, task=task, imgsz=imgsz, name=name)
    result = (poster or post)(f'{base}/api/edge/models', token=token, payload=body, timeout=timeout)
    model = result.get('model') if isinstance(result, dict) else None
    rel = str(weights)
    try:
        rel = weights.relative_to(Path(model_root)).as_posix()
    except ValueError:
        pass
    record(body['sha256'], root, path=rel, name=weights.stem, url=base, model=model or {})
    return {'sha256': body['sha256'], 'filename': body['filename'], 'edge': base, 'model': model or {}}


def probe(url, token=None, fetch=None, timeout=2.0):
    """检查一台边缘端是否在线：能访问 /api/edge/version 就算在线；连不上也返回结果不抛异常。"""
    from app.station.connections import normalize_edge
    try:
        base = normalize_edge(url)
    except ValueError as error:
        return {'online': False, 'error': str(error)}
    started = time.monotonic()
    try:
        (fetch or get)(f'{base}/api/edge/version', token=token, timeout=timeout)
        return {'online': True, 'latencyMs': int((time.monotonic() - started) * 1000)}
    except ValueError as error:
        return {'online': False, 'error': str(error)}


def annotate_targets(targets, token=None, fetch=None, timeout=2.0):
    """给可选目标补上在线状态：在线为 online=True，并带延迟；连不上写 error。"""
    targets = list(targets or [])
    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        states = list(pool.map(lambda item: probe(item['url'], token, fetch, timeout), targets))
    return [{**item, **state} for item, state in zip(targets, states)]


def _norm(value):
    return re.sub(r'[^a-z0-9]+', '', str(value or '').lower())


def match_remote(model, remote):
    """把 PC 模型匹配到边缘端模型库里的一条记录：先比 .pt 指纹，再比 ONNX 指纹，最后按名称。"""
    sha, onnx_sha = model.get('sha256') or '', model.get('onnxSha256') or ''
    for item in remote or []:
        if sha and item.get('sha256') == sha:
            return item
    for item in remote or []:
        if onnx_sha and item.get('onnxSha256') == onnx_sha:
            return item
    wanted = _norm(model.get('name'))
    if wanted:
        for item in remote or []:
            if _norm(item.get('name')) == wanted or _norm(Path(item.get('filename') or '').stem) == wanted:
                return item
    return None


def sync_target(root, url, models, token=None, fetch=None, timeout=5, record_missing=False):
    """读回一台边缘端模型库的全部记录（含手动拷贝的 pt/onnx），匹配到 PC 模型并记下状态。

    record_missing True 时，没匹配上的模型也记一条“该边缘端没有”（显式刷新用）；
    否则只更新已经记录过的目标，避免每张卡片列出所有边缘端。
    返回 {'edge', 'online', 'matched', 'remote', 'results'}；连不上或返回格式不对时抛 ValueError。
    """
    from app.station.connections import normalize_edge
    base = normalize_edge(url)
    data = (fetch or get)(f'{base}/api/edge/models', token=token, timeout=timeout)
    remote = data.get('models') if isinstance(data, dict) else None
    if not isinstance(remote, list):
        raise ValueError(f'{base} 返回的不是模型库列表（该地址可能不是边缘端端服务）')
    existing = _read(root)
    results, matched = [], 0
    for model in models:
        sha = model.get('sha256') or ''
        found = match_remote(model, remote)
        if found is None:
            old = ((existing.get(sha) or {}).get('targets') or {}).get(base)
            if sha and (record_missing or old is not None):
                missing = {'sha256': sha, 'state': 'missing', 'error': '这个边缘端的模型库里没有这个文件'}
                record(sha, root, path=model.get('path', ''), name=model.get('name', ''), url=base, model=missing)
                results.append({'path': model.get('path', ''), **missing})
            continue
        record(sha, root, path=model.get('path', ''), name=model.get('name', ''), url=base, model=found)
        results.append({'path': model.get('path', ''), **found})
        matched += 1
    return {'edge': base, 'online': True, 'matched': matched, 'remote': len(remote), 'results': results}


def mark_unreachable(root, url, error):
    """边缘端连不上时，把还在排队/转换中的目标改成“连不上”，避免页面一直显示过期的“转换中”。"""
    from app.station.connections import normalize_edge
    try:
        base = normalize_edge(url)
    except ValueError:
        base = str(url or '').strip()
    message = str(error or '连不上边缘端')
    with LIST:
        data = _read(root)
        changed = 0
        for entry in data.values():
            targets = entry.get('targets') if isinstance(entry, dict) else None
            if not isinstance(targets, dict):
                continue
            target = targets.get(base)
            if not isinstance(target, dict) or target.get('state') not in ('queued', 'running'):
                continue
            target['state'] = 'unknown'
            target['error'] = message
            changed += 1
        if changed:
            _write(root, data)
        return changed


def sync_targets(root, urls, models, token=None, fetch=None, timeout=2.0, record_missing=False):
    """并发同步多台边缘端；连不上的跳过并带 error，不影响其它目标。"""
    urls = list(urls or [])
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(urls))) as pool:
        futures = [pool.submit(sync_target, root, url, models, token, fetch, timeout, record_missing)
                   for url in urls]
    out = []
    for url, future in zip(urls, futures):
        try:
            out.append(future.result())
        except ValueError as error:
            mark_unreachable(root, url, str(error))
            out.append({'edge': url, 'online': False, 'error': str(error)})
    return out


def trigger_convert(root, url, model, token=None, poster=None, timeout=20):
    """让一台边缘端对模型库里已有的文件触发转换（手动拷贝的 pt 也能转）；结果记回 PC 状态。"""
    from app.station.connections import normalize_edge
    base = normalize_edge(url)
    body = {'sha256': model.get('sha256') or '', 'name': model.get('name') or '',
            'onnxSha256': model.get('onnxSha256') or ''}
    result = (poster or post)(f'{base}/api/edge/models/convert', token=token, payload=body, timeout=timeout)
    info = result.get('model') if isinstance(result, dict) else None
    if not isinstance(info, dict):
        raise ValueError(f'{base} 没有返回转换记录')
    sha = model.get('sha256') or info.get('sha256') or ''
    if sha:
        record(sha, root, path=model.get('path', ''), name=model.get('name', ''), url=base, model=info)
    return {'edge': base, 'model': info}


def rename_edge(root, old_url, new_url):
    """目标边缘端改了地址：把 model_dispatch.json 里旧地址的转换记录迁到新地址，返回迁移的模型数。

    新地址已经有记录时保留新记录（以它为准），只删掉旧地址；这样模型页、上传目标、下发都跟着新地址走。
    """
    from app.station.connections import normalize_edge
    try:
        old = normalize_edge(old_url)
        new = normalize_edge(new_url)
    except ValueError:
        return 0
    if old == new:
        return 0
    with LIST:
        data = _read(root)
        moved = 0
        for entry in data.values():
            targets = entry.get('targets') if isinstance(entry, dict) else None
            if not isinstance(targets, dict) or old not in targets:
                continue
            previous = targets.pop(old)
            if new not in targets and isinstance(previous, dict):
                targets[new] = {**previous, 'edge': new}
            moved += 1
        if moved:
            _write(root, data)
        return moved


def prune_targets(root, keep_urls):
    """只保留当前已配置的目标地址：目标设备改 IP 或移除后，卡片上不再残留旧地址。

    keep_urls 为空（还没配置任何边缘端）时不清理，避免把历史记录全删掉。
    """
    from app.station.connections import normalize_edge
    keep = set()
    for url in keep_urls or []:
        try:
            keep.add(normalize_edge(url))
        except ValueError:
            continue
    if not keep:
        return 0
    with LIST:
        data = _read(root)
        removed = 0
        for entry in data.values():
            targets = entry.get('targets') if isinstance(entry, dict) else None
            if not isinstance(targets, dict):
                continue
            for url in list(targets):
                if url not in keep:
                    targets.pop(url)
                    removed += 1
        if removed:
            _write(root, data)
        return removed


def refresh(root, url, sha, token=None, fetch=None, timeout=15):
    """读回某个边缘端上这个指纹的转换状态并记下来（兼容旧调用）；没有时记 missing。"""
    from app.station.connections import normalize_edge
    base = normalize_edge(url)
    data = (fetch or get)(f'{base}/api/edge/models', token=token, timeout=timeout)
    remote = data.get('models') if isinstance(data, dict) else []
    found = next((m for m in remote if m.get('sha256') == sha), None)
    model = found or {'sha256': sha, 'state': 'missing', 'error': '这个边缘端的模型库里没有收到该权重'}
    record(sha, root, url=base, model=model)
    return model


def annotate(models, root):
    """给模型页的扫描结果补上“在哪些边缘端上转好了”：conversions 与 converted。"""
    data = _read(root)
    for model in models:
        entry = data.get(model.get('sha256') or '') or {}
        targets = entry.get('targets') or {}
        model['conversions'] = targets
        model['converted'] = sorted(url for url, state in targets.items() if state.get('state') == 'done')
        if not model.get('kind'):
            kinds = [state.get('kind') for state in targets.values() if state.get('kind') in ('detector', 'keypoints')]
            if kinds:
                model['kind'] = kinds[0]
    return models


def targets(edges):
    """可选的边缘端目标：按地址去重，并列出用这个地址的工位。"""
    found = {}
    for station_id in edges.station_ids():
        url = edges.get(station_id)
        if url:
            found.setdefault(url, []).append(station_id)
    return [{'url': url, 'stations': sorted(names)} for url, names in sorted(found.items())]


def remotes(sha, root):
    """这个指纹送到过哪些边缘端：按记录里的地址去重排序；没送过返回空列表。"""
    return sorted(((_read(root).get(sha) or {}).get('targets') or {}).keys())


def forget(sha, root):
    """删掉一个指纹的下发记录；权重已经从各处删除时调用，避免页面留着无效状态。"""
    with LIST:
        data = _read(root)
        if data.pop(sha, None) is not None:
            _write(root, data)
