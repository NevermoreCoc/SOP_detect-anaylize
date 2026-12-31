"""独立模型库：接收 PC 上传的 .pt 并在本机转成 TensorRT engine，不绑定任何工位。

职责与位置：PC 的“模型管理”把权重直接传到这里；本模块校验指纹、按 sha256 存盘、在后台
导出 engine，并记录转换状态供 PC 查询。工位绑定随后引用这个指纹时，
`deploy.tensorrt_runtime` 会直接复用这里的 engine——换模型不再需要先把权重下发到工位。
边界：只做接收、转换与查询；不改工位配置、不动生产用的 engines，也不判断哪个工位用哪个模型。

目录（相对工程根）：
  models/library/<sha256>/manifest.json                 该指纹的来源与转换记录
  models/library/<sha256>/<模型名称>/<模型名称>.pt       收到的权重（同一指纹只存一份）
  models/library/<sha256>/<模型名称>/<模型名称>.onnx     可选：上传时一并带来的 ONNX
  models/library/<sha256>/<模型名称>/<模型名称>.engine   本机导出的 engine
三种格式放在同一个目录、基名相同；调用时优先 engine，没有 engine（或输入尺寸不符）就用 .pt。
"""
import base64
import datetime
import hashlib
import json
import logging
import re
import secrets
import shutil
import threading
from pathlib import Path

from edge.tools.paths import ROOT
from edge.tools.storage import now, read_json, write_json

SHA256 = re.compile(r'[0-9a-f]{64}')
FILENAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\.pt')
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
TASKS = {'detector': 'detect', 'keypoints': 'pose'}
DEFAULT_IMGSZ = 640
NAME_MAX = 40
log = logging.getLogger(__name__)

# 本进程里正在转换的指纹（同一指纹可能同时有预登记与 convert 本身，按引用计数）。
# 重启后没有线程在跑的 queued/running 状态就是孤儿记录，status() 读到时会改成 failed。
_ACTIVE = {}
_ACTIVE_LOCK = threading.Lock()


def _active_begin(sha):
    with _ACTIVE_LOCK:
        _ACTIVE[sha] = _ACTIVE.get(sha, 0) + 1


def _active_end(sha):
    with _ACTIVE_LOCK:
        count = _ACTIVE.get(sha, 0) - 1
        if count > 0:
            _ACTIVE[sha] = count
        else:
            _ACTIVE.pop(sha, None)


def _is_active(sha):
    with _ACTIVE_LOCK:
        return _ACTIVE.get(sha, 0) > 0


def _convert_and_release(sha, root=None, half=True, exporter=None, task=''):
    """后台线程入口：转换完成后释放 start_convert/receive 的预登记。"""
    try:
        return convert(sha, root=root, half=half, exporter=exporter, task=task)
    finally:
        _active_end(sha)


def _root(root=None):
    return Path(root or ROOT)


def file_sha256(path):
    """文件内容的 sha256（用于手动拷贝进来的权重按内容识别）。"""
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def clean_name(name, fallback='model'):
    """模型名称的目录名：去掉路径与非法字符，空则用文件名（去扩展名），最多 40 字。"""
    text = BAD_CHARS.sub('-', str(name or '').strip()).strip(' .-')
    return (text or fallback)[:NAME_MAX]


def folder(sha, root=None):
    """该指纹在模型库里的目录：权重、onnx、engine 与 manifest 都放这里。"""
    return _root(root) / 'models' / 'library' / sha


def weights_path(sha, filename, root=None, name=''):
    """该指纹的权重在本机的位置：models/library/<sha256>/<模型名称>/<模型名称>.pt。

    同一指纹只存一份；三种格式（pt/onnx/engine）基名都用模型名称，放在同一个目录里。
    """
    path = Path(filename).name
    stem = clean_name(name, Path(path).stem)
    return folder(sha, root) / stem / f'{stem}.pt'


def onnx_path(sha, root=None, name=''):
    """可选 ONNX 的位置：与 .pt 同目录、同基名；name 取不到时按目录里已有的 .pt 推断。"""
    stem = clean_name(name) if name else _stem_of(sha, root)
    return folder(sha, root) / stem / f'{stem}.onnx'


def engine_path(sha, root=None, name=''):
    """本机导出的 engine 位置：与 .pt 同目录、同基名（调用时优先用它）。"""
    stem = clean_name(name) if name else _stem_of(sha, root)
    return folder(sha, root) / stem / f'{stem}.engine'


def _stem_of(sha, root=None):
    """模型库里这个指纹的基名（= 模型名称）；没有权重时退回 model。"""
    found = next(folder(sha, root).glob('*/*.pt'), None) if folder(sha, root).is_dir() else None
    return found.parent.name if found else 'model'


def manifest_path(sha, root=None):
    return folder(sha, root) / 'manifest.json'


def load(sha, root=None):
    """读一个指纹的模型库记录；没有收到过这个指纹时返回 None。"""
    path = manifest_path(sha, root)
    return read_json(path) if path.exists() else None


def _rel(path, root_dir):
    try:
        return Path(path).relative_to(root_dir).as_posix()
    except ValueError:
        return str(path)


def _sibling(path, suffix):
    candidate = Path(path).with_suffix(suffix)
    return candidate if candidate.is_file() else None


def _name_of(path, root_dir):
    """手动拷贝文件的模型名称：models/library/<指纹>/<名称>/<文件> 用目录名，其余用文件名去扩展名。"""
    rel = Path(path).relative_to(root_dir).parts
    if len(rel) >= 5 and rel[0] == 'models' and rel[1] == 'library':
        return Path(path).parent.name
    return Path(path).stem


def _with_files(info, root_dir):
    """给 manifest 记录补上磁盘上的文件情况：pt / onnx / engine 是否都在。"""
    sha = str(info.get('sha256') or '').lower()
    folder_path = folder(sha, root_dir) if sha else None
    pt = None
    declared = info.get('path')
    if declared:
        candidate = root_dir / declared
        if candidate.is_file() and candidate.suffix.lower() == '.pt':
            pt = candidate
    if pt is None and folder_path is not None and folder_path.is_dir():
        pt = next((p for p in sorted(folder_path.rglob('*.pt')) if p.is_file()), None)
    onnx = None
    declared_onnx = info.get('onnx')
    if declared_onnx:
        candidate = root_dir / declared_onnx
        if candidate.is_file():
            onnx = candidate
    if onnx is None and pt is not None:
        onnx = _sibling(pt, '.onnx')
    if onnx is None and folder_path is not None and folder_path.is_dir():
        onnx = next((p for p in sorted(folder_path.rglob('*.onnx')) if p.is_file()), None)
    engines = [e for e in info.get('engines') or []
               if isinstance(e, dict) and (root_dir / str(e.get('engine') or '')).is_file()]
    engine_file = engines[0].get('engine') if engines else None
    if not engine_file and folder_path is not None and folder_path.is_dir():
        found = next((p for p in sorted(folder_path.rglob('*.engine')) if p.is_file()), None)
        engine_file = _rel(found, root_dir) if found else None
    info['files'] = {'pt': pt is not None, 'onnx': onnx is not None, 'engine': bool(engine_file)}
    if pt is not None:
        info.setdefault('filename', pt.name)
        info['path'] = _rel(pt, root_dir)
    if onnx is not None:
        info['onnx'] = _rel(onnx, root_dir)
    return info


def _manual_records(root_dir):
    """扫描模型库里手动拷贝进来的 .pt / .onnx（models/library 与 models/pt），没有 manifest 的也列出来。"""
    records = []
    library = root_dir / 'models' / 'library'
    folders = []
    if library.is_dir():
        for folder_path in sorted(p for p in library.iterdir() if p.is_dir()):
            if not (folder_path / 'manifest.json').is_file():
                folders.append(folder_path)
    pt_dir = root_dir / 'models' / 'pt'
    if pt_dir.is_dir():
        folders.append(pt_dir)
    for base in folders:
        groups = {}
        for path in sorted(base.rglob('*')):
            if not path.is_file() or path.suffix.lower() not in ('.pt', '.onnx'):
                continue
            groups.setdefault((path.parent, path.stem), {})[path.suffix.lower()] = path
        for (parent, _stem), files in sorted(groups.items(), key=lambda item: str(item[0])):
            pt, onnx = files.get('.pt'), files.get('.onnx')
            main = pt or onnx
            if main is None:
                continue
            sha = file_sha256(pt) if pt is not None else file_sha256(onnx)
            engine = _sibling(main, '.engine')
            record = {'sha256': sha, 'filename': main.name, 'name': _name_of(main, root_dir),
                      'path': _rel(main, root_dir), 'manual': True,
                      'files': {'pt': pt is not None, 'onnx': onnx is not None, 'engine': engine is not None},
                      'receivedAt': datetime.datetime.fromtimestamp(main.stat().st_mtime).isoformat(timespec='seconds'),
                      'engines': [], 'state': 'files' if pt is not None else 'onnx',
                      'task': '', 'kind': '', 'error': None}
            if onnx is not None:
                record['onnx'] = _rel(onnx, root_dir)
                if pt is None:
                    record['onnxSha256'] = sha
            records.append(record)
    return records


def status(root=None):
    """全部模型库记录（含手动拷贝进来的文件），按收到时间倒序；PC 用它显示转换状态与拷贝情况。"""
    root_dir = _root(root)
    found = {}
    folder_root = root_dir / 'models' / 'library'
    if folder_root.is_dir():
        for path in folder_root.glob('*/manifest.json'):
            try:
                info = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not isinstance(info, dict):
                continue
            info['sha256'] = str(info.get('sha256') or path.parent.name).lower()
            if info.get('state') in ('queued', 'running') and not _is_active(info['sha256']):
                info.update(state='failed', progress=1.0, finishedAt=now(),
                            error='转换任务已中断（Orin 重启或转换线程已退出），请重新触发转换')
                _save(info['sha256'], info, root_dir)
            found[info['sha256']] = _with_files(info, root_dir)
    for record in _manual_records(root_dir):
        sha = record['sha256']
        if sha in found:
            existing = found[sha]
            existing['files'] = {key: bool((existing.get('files') or {}).get(key) or record['files'].get(key))
                                 for key in ('pt', 'onnx', 'engine')}
            if record.get('onnx') and not existing.get('onnx'):
                existing['onnx'] = record['onnx']
            continue
        found[sha] = record
    return sorted(found.values(), key=lambda m: m.get('receivedAt') or '', reverse=True)


def _key(value):
    return re.sub(r'[^a-z0-9]+', '', str(value or '').lower())


def locate(sha='', name='', onnx_sha='', root=None):
    """在模型库（含手动拷贝的文件）里按 .pt 指纹、ONNX 指纹或名称找一个记录；找不到返回 None。"""
    sha, onnx_sha = str(sha or '').strip().lower(), str(onnx_sha or '').strip().lower()
    records = status(root)
    for record in records:
        if sha and record.get('sha256') == sha:
            return record
    for record in records:
        if onnx_sha and (record.get('onnxSha256') == onnx_sha
                         or (not (record.get('files') or {}).get('pt') and record.get('sha256') == onnx_sha)):
            return record
    if name:
        wanted = _key(name)
        for record in records:
            if _key(record.get('name')) == wanted or _key(Path(record.get('filename') or '').stem) == wanted:
                return record
    return None


def adopt(sha, root=None):
    """把手动拷贝进来、还没有 manifest 的权重登记进模型库（补 manifest），返回记录。"""
    sha = str(sha or '').strip().lower()
    if not SHA256.fullmatch(sha):
        raise ValueError('sha256 必须是 64 位十六进制')
    info = load(sha, root)
    if info is not None:
        return info
    record = next((r for r in status(root) if r.get('sha256') == sha), None)
    if record is None or not (record.get('files') or {}).get('pt'):
        raise ValueError('模型库里没有这个模型的 .pt 权重，无法转换（只有 ONNX 时要先补 .pt）')
    info = {'sha256': sha, 'filename': record.get('filename') or 'model.pt',
            'name': record.get('name') or Path(record.get('filename') or 'model').stem,
            'path': record.get('path'), 'by': '手动拷贝', 'source': '手动拷贝', 'note': '',
            'receivedAt': record.get('receivedAt') or now(), 'engines': [],
            'state': 'queued', 'progress': 0.0, 'imgsz': DEFAULT_IMGSZ,
            'task': record.get('task') or '', 'kind': record.get('kind') or '', 'manual': True}
    if record.get('onnx'):
        info['onnx'] = record['onnx']
    _save(sha, info, root)
    return info


def start_convert(sha, root=None, half=True, exporter=None, task='', wait=False):
    """对模型库里已有的权重触发转换：手动拷贝的 .pt 也能补登记后转 engine，立即返回排队记录。"""
    sha = str(sha or '').strip().lower()
    if not SHA256.fullmatch(sha):
        raise ValueError('sha256 必须是 64 位十六进制')
    info = load(sha, root)
    if info is None:
        info = adopt(sha, root)
    elif not (_root(root) / str(info.get('path') or '')).is_file():
        raise ValueError('模型库里缺少这个模型的 .pt 权重，无法转换')
    _active_begin(sha)
    try:
        info.update(state='queued', progress=0.0, error=None,
                    job=f"{sha[:12]}-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}")
        _save(sha, info, root)
    except Exception:
        _active_end(sha)
        raise
    if wait:
        try:
            return convert(sha, root=root, half=half, exporter=exporter, task=task)
        finally:
            _active_end(sha)
    try:
        threading.Thread(target=_convert_and_release, name=f'library-export-{sha[:12]}', daemon=True,
                         args=(sha, root, half, exporter, task)).start()
    except Exception:
        _active_end(sha)
        raise
    return load(sha, root)


def engine_for(sha, imgsz=None, root=None):
    """该指纹在某个输入尺寸下已导出的 engine 文件；没有就返回 None。

    imgsz 缺省按 640；engine 的输入尺寸必须与绑定里的 predict.imgsz 一致才能复用，
    否则按绑定再导一次，避免拿尺寸不符的 engine 上线。
    """
    if not sha:
        return None
    info = load(sha, root)
    if not info:
        return None
    wanted = int(imgsz or DEFAULT_IMGSZ)
    for engine in info.get('engines') or []:
        if int(engine.get('imgsz') or DEFAULT_IMGSZ) != wanted:
            continue
        path = _root(root) / engine['engine']
        if path.is_file():
            return path
    return None


def _save(sha, info, root=None):
    write_json(manifest_path(sha, root), info)


def receive(data, root=None, task='', imgsz=DEFAULT_IMGSZ, half=True, by=None, wait=False, exporter=None):
    """接收一个 .pt（base64）+ sha256，存进模型库并在后台导出 engine。

    参数：data 含 sha256、filename、contentBase64，可选 name（模型名称）/by/source/note/task/imgsz；
    root 工程根；task 权重任务类型（detect/pose，空则转换时从权重里读）；imgsz 目标输入尺寸；
    half 是否半精度；by 操作人（缺省取 data.by）；wait True 时同步导出（测试用）；
    exporter 导出函数（测试注入）。
    返回：模型库记录（state 从 queued 开始；wait 时为导出后的结果）。
    异常：sha256 或文件名格式不对、base64 无效、内容与指纹不符、或同指纹已存但内容不一致时
    抛 ValueError——此时不落盘也不排队。
    """
    by = str((data.get('by') if by is None else by) or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    sha = str(data.get('sha256') or '').strip().lower()
    if not SHA256.fullmatch(sha):
        raise ValueError('sha256 必须是 64 位十六进制')
    filename = str(data.get('filename') or '').strip()
    if not FILENAME.fullmatch(filename):
        raise ValueError('filename 必须是 .pt 文件名（字母、数字、点、下划线、连字符）')
    try:
        payload = base64.b64decode(str(data.get('contentBase64') or ''), validate=True)
    except (ValueError, TypeError):
        raise ValueError('contentBase64 不是有效的 base64')
    if hashlib.sha256(payload).hexdigest() != sha:
        raise ValueError('收到的权重与 sha256 不符（文件损坏或被改动）')
    imgsz = int(data.get('imgsz') or imgsz)
    task = str(data.get('task') or task or '').strip()
    name = clean_name(data.get('name'), Path(filename).stem)
    root_dir = _root(root)
    info = load(sha, root)
    path = weights_path(sha, info.get('filename') or filename, root, info.get('name') or name) if info \
        else weights_path(sha, filename, root, name)
    if path.exists() and path.read_bytes() != payload:
        raise ValueError(f'模型库里 {sha[:12]} 的权重与这次收到的内容不一致，请检查文件')
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    if info is None:
        info = {'sha256': sha, 'filename': filename, 'name': name, 'path': path.relative_to(root_dir).as_posix(),
                'by': by, 'source': str(data.get('source') or '').strip(),
                'note': str(data.get('note') or '').strip(),
                'receivedAt': now(), 'engines': []}
    onnx = str(data.get('onnxBase64') or '').strip()
    if onnx:                    # 选传：与 .pt 同目录同基名，供以后换导出方式用；调用时仍优先 engine
        try:
            blob = base64.b64decode(onnx, validate=True)
        except (ValueError, TypeError):
            raise ValueError('onnxBase64 不是有效的 base64')
        target = onnx_path(sha, root, info.get('name') or name)
        if not target.exists() or target.read_bytes() != blob:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
        info['onnx'] = target.relative_to(root_dir).as_posix()
    _active_begin(sha)
    try:
        info['state'] = 'queued'
        info['progress'] = 0.0
        info['imgsz'] = imgsz
        info['task'] = task or info.get('task') or ''
        info['error'] = None
        info['job'] = f"{sha[:12]}-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        _save(sha, info, root)
    except Exception:
        _active_end(sha)
        raise
    log.info('模型库收到 %s（%s），排队导出 engine', filename, sha[:12])
    if wait:
        try:
            return convert(sha, root=root, half=half, exporter=exporter, task=task)
        finally:
            _active_end(sha)
    try:
        threading.Thread(target=_convert_and_release, name=f'library-export-{sha[:12]}', daemon=True,
                         args=(sha, root, half, exporter, task)).start()
    except Exception:
        _active_end(sha)
        raise
    return load(sha, root)


def convert(sha, root=None, half=True, exporter=None, task=''):
    """把模型库里的一条权重导出成 engine，更新记录并返回它。

    参数：sha 权重指纹；root 工程根；half 是否半精度；exporter 导出函数（测试注入）；
    task 任务类型（空则按权重里的 task 判断）。
    返回：更新后的模型库记录；转换失败时 state=failed 并带 error，不向调用方抛异常——
    模型库转换失败不影响工位正在用的 engine。
    """
    _active_begin(sha)
    try:
        return _convert(sha, root=root, half=half, exporter=exporter, task=task)
    finally:
        _active_end(sha)


def _convert(sha, root=None, half=True, exporter=None, task=''):
    root_dir = _root(root)
    info = load(sha, root)
    if info is None:
        raise ValueError(f'模型库里没有指纹 {sha}')
    imgsz = int(info.get('imgsz') or DEFAULT_IMGSZ)
    try:
        info.update(state='running', progress=0.2, error=None)
        _save(sha, info, root)
        task = task or info.get('task') or _task_of(root_dir / info['path'])
        kind = next((k for k, v in TASKS.items() if v == task), None)
        if kind is None:
            raise ValueError(f'只支持检测（detect）与关键点（pose）模型，这个权重是：{task or "未知类型"}')
        info['task'], info['kind'] = task, kind
        target = engine_path(sha, root, info.get('name'))
        entry = {'model': sha[:12], 'kind': kind, 'task': task, 'weights': info['path'], 'sha256': sha,
                 'imgsz': imgsz, 'engine': target.relative_to(root_dir).as_posix()}
        if exporter is None:
            from edge.station.models import export_entry     # 延迟导入：models 依赖本模块的调用方
            exporter = export_entry
        done = exporter(entry, root=root_dir, half=half)
        # engine 与权重同目录同基名，一个指纹只留一份：重新转换会覆盖它。
        info.update(state='done', progress=1.0, finishedAt=now(), engines=[
            {'imgsz': imgsz, 'engine': done['engine'], 'engineSha256': done.get('engineSha256'),
             'half': bool(done.get('half', half)), 'exportedAt': now()}])
    except Exception as error:      # 失败只记在模型库上，不动工位正在用的 engine
        info.update(state='failed', progress=1.0, finishedAt=now(),
                    error=f'{type(error).__name__}: {error}')
        log.warning('模型库 %s 导出 engine 失败：%s', sha[:12], info['error'])
        log.debug('模型库导出失败', exc_info=True)
    _save(sha, info, root)
    return info


def _task_of(weights):
    """权重里登记的任务类型（detect/pose）；读不出来时返回空字符串。"""
    try:
        from ultralytics import YOLO
        return str(getattr(YOLO(str(weights)), 'task', '') or '')
    except Exception:
        return ''


def binding_uses(sha, root=None, bindings=None):
    """哪些已发布工位绑定还在引用这个指纹：[(绑定 id, 版本)]，空表示没人用。"""
    folder = Path(bindings) if bindings else _root(root) / 'config' / 'pushed' / 'published' / 'bindings'
    found = []
    for path in folder.glob('*/v*.json'):
        try:
            binding = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if any((spec or {}).get('sha256') == sha for spec in (binding.get('models') or {}).values()):
            found.append((binding.get('id') or path.parent.name, binding.get('version') or path.stem))
    return found


def delete(sha, root=None, bindings=None):
    """从独立模型库删掉一个指纹的权重与 engine；仍被已发布绑定引用时拒绝。

    参数：sha 权重指纹；root 工程根；bindings 已发布绑定目录（缺省按工程根拼）。
    返回：{'sha256', 'removed': [相对路径]}；没有这个指纹时 removed 为空——删除是幂等的。
    异常：指纹格式不对、或还有工位绑定引用它时抛 ValueError：engine 可能正被工位使用，
    要先在 PC 里让对象不再用这个模型并下发新版本。
    """
    sha = str(sha or '').strip().lower()
    if not SHA256.fullmatch(sha):
        raise ValueError('sha256 必须是 64 位十六进制')
    used = binding_uses(sha, root, bindings)
    if used:
        names = '、'.join(f'{name} v{version}' for name, version in used)
        raise ValueError(f'还有工位绑定在用这个模型（{names}），请在 PC 里解除对象占用并下发新版本后再删除')
    root_dir = _root(root)
    removed = []
    for path in (folder(sha, root), root_dir / 'models' / 'engines' / 'library' / sha):
        if path.is_dir():
            shutil.rmtree(path)
            removed.append(path.relative_to(root_dir).as_posix())
    # 手动拷贝到 models/pt 等目录的同一指纹文件也一并删掉，避免下次扫描又冒出来。
    for record in _manual_records(root_dir):
        if record.get('sha256') != sha:
            continue
        for key in ('path', 'onnx'):
            candidate = root_dir / str(record.get(key) or '')
            if record.get(key) and candidate.is_file():
                candidate.unlink()
                removed.append(candidate.relative_to(root_dir).as_posix())
    if removed:
        log.info('模型库删除 %s：%s', sha[:12], '、'.join(removed))
    return {'sha256': sha, 'removed': removed}
