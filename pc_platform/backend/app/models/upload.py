"""新训练模型的入库：把本地训练好的 .pt 上传进平台模型库（models/ 目录）。

存到 `models/<名称>/fit/weights/last.pt`，与训练脚本产物同一布局；同目录写
`fit/upload.json` 记录任务类型（detect/pose）、类别名、来源、操作人与上传时间。
模型页只扫描 models/ 目录，训练产物（outputs/）不在模型管理页显示。
边界：只接收 Ultralytics `.pt`；不训练、不导出 engine（engine 由边缘端按本机 TensorRT 生成）。
校验不通过不落库；同一份权重重复上传直接复用已有条目，不产生副本。
"""
import datetime
import json
import re
import shutil
import uuid
from pathlib import Path

from app.models import registry

WEIGHT_SUFFIX = '.pt'
ONNX_SUFFIX = '.onnx'
MAX_BYTES = 512 * 1024 * 1024
ZIP_MAGIC = b'PK\x03\x04'          # Ultralytics .pt 是 zip 容器，先看魔数再交给 ultralytics 校验
TASKS = {'detect': 'detector', 'pose': 'keypoints'}
NAME_MAX = 40
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def uploads_root(root):
    """模型库根目录：models/ 下的模型都在这里。"""
    return Path(root) / 'models'


def clean_name(filename, name=''):
    """上传后的显示名：优先用填写的名称，其次文件名去扩展名；去掉路径与非法字符。"""
    stem = Path(str(filename or '')).name
    for suffix in (WEIGHT_SUFFIX, ONNX_SUFFIX):
        if stem.lower().endswith(suffix):
            stem = stem[:-len(suffix)]
            break
    text = BAD_CHARS.sub('-', str(name or stem or 'model').strip()).strip(' .-')
    return (text or 'model')[:NAME_MAX]


def temp_path(root, filename='model.pt'):
    """上传过程中的临时文件：放 .incoming/，校验通过才移入模型库。"""
    folder = uploads_root(root) / '.incoming'
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(str(filename or '')).suffix.lower()
    return folder / f'{uuid.uuid4().hex}{suffix if suffix in (WEIGHT_SUFFIX, ONNX_SUFFIX) else WEIGHT_SUFFIX}'


def inspect(path):
    """读出权重里的任务类型与类别名（需要 ultralytics）；坏文件会在这里抛异常。"""
    from ultralytics import YOLO
    model = YOLO(str(path))
    return {'task': str(getattr(model, 'task', '') or ''), 'names': registry.names_list(getattr(model, 'names', {}) or {})}


def path_of(root, meta_path):
    """upload.json 的路径 → 权重相对路径（相对 model_root）。"""
    folder = Path(meta_path).parents[1].name
    return f'models/{folder}/fit/weights/last.pt'


def existing(sha, root):
    """同一指纹是否已上传过；有就返回已有条目（含 duplicate 标记）。"""
    for meta_path in uploads_root(root).glob('*/fit/upload.json'):
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if meta.get('sha256') == sha:
            return {**meta, 'path': path_of(root, meta_path), 'kind': TASKS.get(meta.get('task')),
                    'duplicate': True}
    return None


def _unique(folder, name):
    """同名的上传不覆盖：依次用 名称-2、名称-3……"""
    candidate, n = folder / name, 2
    while candidate.exists():
        candidate = folder / f'{name}-{n}'
        n += 1
    return candidate


def save_onnx(root, weights_path, temp, max_bytes=MAX_BYTES):
    """给模型库里已有的权重补一个同名 ONNX（选填）：存在权重旁边，送达边缘端时一起带过去。

    参数：root 模型根；weights_path 该模型的权重路径（models/<名称>/fit/weights/last.pt）；
    temp 上传写好的临时文件；max_bytes 体积上限。
    返回 ONNX 的相对路径 models/<名称>/fit/weights/last.onnx。
    异常：路径不在模型库、模型不存在、文件为空或超过上限时抛 ValueError，临时文件会被清掉。
    """
    parts = Path(str(weights_path or '')).parts
    if len(parts) != 5 or parts[0] != 'models' or parts[2:] != ('fit', 'weights', 'last.pt'):
        raise ValueError('只能给 PC 模型库（models/）里的模型补 ONNX')
    if not (uploads_root(root) / parts[1] / 'fit' / 'weights' / 'last.pt').is_file():
        raise ValueError(f'找不到模型：{weights_path}')
    temp = Path(temp)
    try:
        size = temp.stat().st_size if temp.exists() else 0
        if size == 0:
            raise ValueError('上传的 ONNX 文件是空的')
        if size > max_bytes:
            raise ValueError(f'ONNX 文件超过 {max_bytes // (1024 * 1024)} MB，不适合上传')
        target = uploads_root(root) / parts[1] / 'fit' / 'weights' / f'last{ONNX_SUFFIX}'
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(temp), str(target))
        return f'models/{parts[1]}/fit/weights/last{ONNX_SUFFIX}'
    finally:
        if temp.exists():
            temp.unlink()


def save_onnx_upload(root, temp, filename, name='', by='', source='', note='', max_bytes=MAX_BYTES):
    """上传单独的 .onnx：有同名模型就补到它的权重旁边，没有就建一个只有 ONNX 的模型条目。

    返回 {'path': 模型条目路径（已有模型是 .pt 路径，新建的是 .onnx 路径）, 'onnx': onnx 相对路径,
          'attached': 是否补到了已有模型, 'name': 名称}。
    异常：空文件、超过上限时抛 ValueError，临时文件会被清掉。
    """
    temp = Path(temp)
    try:
        size = temp.stat().st_size if temp.exists() else 0
        if size == 0:
            raise ValueError('上传的 ONNX 文件是空的')
        if size > max_bytes:
            raise ValueError(f'ONNX 文件超过 {max_bytes // (1024 * 1024)} MB，不适合上传')
        folder_name = clean_name(filename, name)
        base = uploads_root(root)
        candidates = [base / folder_name / 'fit' / 'weights' / 'last.pt',
                      base / f'{folder_name}.pt', base / folder_name / f'{folder_name}.pt']
        pt = next((p for p in candidates if p.is_file()), None)
        if pt is not None:
            target = pt.with_suffix(ONNX_SUFFIX)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(temp), str(target))
            rel_pt = pt.relative_to(Path(root)).as_posix()
            return {'path': rel_pt, 'onnx': target.relative_to(Path(root)).as_posix(),
                    'attached': True, 'name': registry.model_name(rel_pt)}
        folder = base / folder_name
        weights_dir = folder / 'fit' / 'weights'
        reusable = (weights_dir / f'last{ONNX_SUFFIX}').is_file() and not (weights_dir / 'last.pt').exists() \
            and not (folder / 'fit' / 'upload.json').exists()
        if not reusable:
            folder = _unique(base, folder_name)
        weights = folder / 'fit' / 'weights' / f'last{ONNX_SUFFIX}'
        weights.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(temp), str(weights))
        return {'path': weights.relative_to(Path(root)).as_posix(),
                'onnx': weights.relative_to(Path(root)).as_posix(), 'attached': False, 'name': folder.name}
    finally:
        if temp.exists():
            temp.unlink()


def rename(root, weights_path, new_name):
    """改 PC 模型库里一个模型的名字：整个 `models/<旧名>/` 目录改名，并同步 upload.json 的 name。

    参数：root 模型根；weights_path 现在的权重路径（models/<名称>/fit/weights/last.pt）；
    new_name 新名字（与上传同样清洗：去非法字符、最多 40 字）。
    返回 {'oldName', 'name', 'path'}；新名字与已有模型重名时抛 ValueError（不覆盖、不自动加序号）。
    异常：路径不是 PC 模型库里的权重、模型不存在、新名字为空或重名时抛 ValueError。
    """
    parts = Path(str(weights_path or '')).parts
    if len(parts) != 5 or parts[0] != 'models' or parts[2:] != ('fit', 'weights', 'last.pt'):
        raise ValueError('只能改 PC 模型库（models/）里的模型名')
    if not str(new_name or '').strip():
        raise ValueError('请填写新的模型名')
    current, folder = parts[1], uploads_root(root)
    name = clean_name('', new_name)
    path = f'models/{name}/fit/weights/last.pt'
    if name == current:
        return {'oldName': current, 'name': name, 'path': path}
    if not (folder / current / 'fit' / 'weights' / 'last.pt').is_file():
        raise ValueError(f'找不到模型：{weights_path}')
    if (folder / name).exists():
        raise ValueError(f'已有名为 {name} 的模型，请换一个名字')
    (folder / current).rename(folder / name)
    meta_path = folder / name / 'fit' / 'upload.json'
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            meta = None
        if isinstance(meta, dict):
            meta['name'] = name
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'oldName': current, 'name': name, 'path': path}


def save(root, temp, filename, name='', by='', source='', note='', inspector=None, max_bytes=MAX_BYTES):
    """校验临时文件并移入模型库，返回 {name, path, sha256, kind, task, classes[, duplicate]}。

    参数：root 模型根（model_root）；temp 上传写好的临时文件；filename 原始文件名；
    name 显示名（空则用文件名）；by 操作人；source/note 备注来源与说明；
    inspector 读权重的函数（测试注入）；max_bytes 体积上限。
    异常：空文件、非 .pt、超过上限、任务类型不支持、权重损坏时抛 ValueError，临时文件会被清掉。
    """
    temp = Path(temp)
    try:
        size = temp.stat().st_size if temp.exists() else 0
        if size == 0:
            raise ValueError('上传的文件是空的')
        if size > max_bytes:
            raise ValueError(f'权重文件超过 {max_bytes // (1024 * 1024)} MB，不适合上传')
        with temp.open('rb') as handle:
            if handle.read(len(ZIP_MAGIC)) != ZIP_MAGIC:
                raise ValueError('不是 Ultralytics 的 .pt 权重文件（内容不是 zip 容器）')
        sha = registry.file_sha256(temp)
        found = existing(sha, root)
        if found is not None:
            return found
        meta = (inspector or inspect)(temp)
        task = str(meta.get('task') or '')
        if task not in TASKS:
            raise ValueError(f'只支持检测（detect）与关键点（pose）模型，这个权重是：{task or "未知类型"}')
        clean = clean_name(filename, name)
        folder = uploads_root(root) / clean
        weights_dir = folder / 'fit' / 'weights'
        reusable = (weights_dir / f'last{ONNX_SUFFIX}').is_file() and not (weights_dir / 'last.pt').exists() \
            and not (folder / 'fit' / 'upload.json').exists()
        if not reusable:
            folder = _unique(uploads_root(root), clean)
        fit = folder / 'fit'
        weights = fit / 'weights' / 'last.pt'
        weights.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(temp), str(weights))
        uploaded = {'task': task, 'names': meta.get('names') or [], 'sha256': sha, 'sizeBytes': size,
                    'originalFilename': Path(str(filename or '')).name, 'name': folder.name,
                    'by': str(by or '').strip(), 'source': str(source or '').strip(),
                    'note': str(note or '').strip(),
                    'uploadedAt': datetime.datetime.now().isoformat(timespec='seconds')}
        (fit / 'upload.json').write_text(json.dumps(uploaded, ensure_ascii=False, indent=2), encoding='utf-8')
        return {**uploaded, 'path': f'models/{folder.name}/fit/weights/last.pt',
                'kind': TASKS[task], 'classes': uploaded['names']}
    finally:
        if temp.exists():      # 校验失败或已移动：临时文件一律不留在 .incoming/
            temp.unlink()
