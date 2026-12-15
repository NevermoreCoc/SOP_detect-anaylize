"""模型下发与本地 TensorRT 转换（设计.md 4.1 第 2 条、6.2 第 1～2 条）。

PC 只下发训练好的 .pt 与模型配置；engine 必须在本机按板卡的 TensorRT 版本生成，不能从
别的机器拷。这里接收权重、校验 sha256、在后台线程导出 engine，并把进度和失败原因写进
platform_data/stations/<id>/conversion.json，供 PC 回执与看板查询。

约定：
- 权重指纹必须与工位绑定里登记的模型指纹一致（先下发引用它的绑定版本，再下发 .pt），
  否则拒收，避免把不对的模型挂到工位上。
- 转换失败保留原来的 engine，生产不中断；engine 先写临时文件，成功后原子替换。
- 工位绑定的模型没转完时状态是 partial（列出还缺哪些），转完才切工位的 engines 并重启实时识别。
- 转换成功后按绑定写 models/engines/<binding>-v<version>/manifest.json。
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

import edge.core.config
from edge.core.paths import ROOT
from edge.core.run.videos import file_sha256
from edge.records.cycles import append_line
from edge.station import deploy, stations
from edge.storage import read_json, read_jsonl

TASKS = {'detector': 'detect', 'keypoints': 'pose'}
SHA256 = re.compile(r'[0-9a-f]{64}')
FILENAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\.pt')
log = logging.getLogger(__name__)


def now():
    """当前墙上时间，带时区的 ISO 字符串（秒精度），写进转换任务记录。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def _write_json(path, data):
    """原子写 JSON：先写 .tmp 再替换，避免转换过程中断电留下半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def current(store, station_id):
    """该工位最近一次转换任务；从没下发过模型时返回 {'state': 'idle'}。"""
    path = store.station_dir(station_id) / 'conversion.json'
    return read_json(path) if path.exists() else {'state': 'idle'}


def history(store, station_id, limit=None):
    """转换流水，按时间顺序；limit 只取最后几条（给 PC 回执与排查用）。"""
    records = read_jsonl(store.station_dir(station_id) / 'conversions.jsonl')
    return records[-limit:] if limit else records


def _save(store, station_id, job, append=False):
    """写转换任务状态；append=True 时同时在流水里追加一条（开始/结束/失败要留痕）。"""
    _write_json(store.station_dir(station_id) / 'conversion.json', job)
    if append:
        append_line(store.station_dir(station_id) / 'conversions.jsonl', job)


def _announce(live, station_id, job, message):
    """转换进度通知：写日志，并发布到工位事件总线。

    PC / 看板订阅 WS 或 SSE 就能看到“排到第几个模型、成功还是失败”，不必轮询
    /models/conversion；live 为 None（纯离线处理）时只写日志。
    通知在状态已经落盘之后发出，失败不影响转换本身。
    """
    log.info('%s 模型转换 %s：%s', station_id, job['id'], message)
    if live is None:
        return
    live.hub(station_id).publish({'type': 'model_conversion', 'station': station_id, 'message': message,
                                  'job': job['id'], 'state': job['state'], 'progress': job.get('progress'),
                                  'current': job.get('current'), 'missing': job.get('missing'),
                                  'error': job.get('error')})


def export_entry(entry, half=True, root=ROOT):
    """把一个模型导出成 engine，在本机用这张板的 TensorRT 构建。

    参数：entry 含 model、weights、engine、task、imgsz、sha256；half 是否半精度；
    root 工程根（相对路径的基准）。
    返回：entry 加上 half 与 engineSha256。
    异常：权重指纹与登记不一致、导出为空时抛 ValueError——宁可失败也不能把对不上的权重上线。
    只有导出完整后才把 .engine 原子替换到目标位置，失败时旧 engine 继续可用。
    """
    from ultralytics import YOLO
    root = Path(root)
    weights = Path(entry['weights'])
    weights = weights if weights.is_absolute() else root / weights
    if entry.get('sha256') and file_sha256(weights) != entry['sha256']:
        raise ValueError(f'{entry["model"]} 的权重与登记的指纹不一致：{weights}')
    built = Path(YOLO(str(weights), task=entry['task']).export(format='engine', half=half, imgsz=entry['imgsz'],
                                                                device=0))
    target = Path(entry['engine'])
    target = target if target.is_absolute() else root / target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.engine.tmp')
    shutil.move(str(built), str(tmp))
    tmp.replace(target)
    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError(f'{entry["model"]} 导出的 engine 为空')
    return {**entry, 'half': half, 'engineSha256': file_sha256(target)}


def _entries(job, binding, models, out_dir):
    """把要转的模型展开成导出任务清单：每个模型一条，带 task、imgsz 与目标 engine 路径。

    非检测/关键点类的模型（如分类）不在 TASKS 里，这里只处理调用方传进来的 models。
    """
    entries = []
    for model in models:
        spec = binding['models'][model]
        entries.append({'model': model, 'kind': spec['kind'], 'task': TASKS[spec['kind']], 'weights': job['file'],
                        'sha256': job['sha256'], 'imgsz': spec.get('predict', {}).get('imgsz', 640),
                        'engine': (Path(out_dir) / f'{model}.engine').as_posix()})
    return entries


def convert(store, station_id, job, binding, configs=edge.core.config.CONFIG_ROOT, root=ROOT, live=None, exporter=None):
    """把这份指纹在绑定里引用的每个模型都导出成 engine，然后才把工位切过去。

    参数：store 数据存储；station_id 工位；job 转换任务（就地更新 state/progress）；
    binding 工位绑定；configs 配置根；root 工程根；live 运行时管理器；exporter 导出函数（可注入）。
    返回：更新后的 job；state 取 done（已切换）／partial（还缺模型，保留现状）／failed。
    异常：内部捕获所有异常写进 job['error']，不向调用方抛——旧 engine 继续用，生产不中断。
    每个模型导出前后都会落一次进度，PC 与看板据此显示到第几个模型。
    """
    exporter = exporter or export_entry
    root = Path(root)
    out_dir = root / 'models' / 'engines' / f"{binding['id']}-v{binding['version']}"
    entries = _entries(job, binding, job['models'], out_dir)
    exported = []
    try:
        for n, entry in enumerate(entries, 1):
            job.update(state='running', current=entry['model'], progress=round((n - 1) / len(entries), 3))
            _save(store, station_id, job)
            _announce(live, station_id, job, f"正在转换 {entry['model']}（{n}/{len(entries)}）")
            exported.append(exporter(entry, root=root))
        manifest_path = out_dir / 'manifest.json'
        kept = []
        if manifest_path.exists():
            previous = json.loads(manifest_path.read_text(encoding='utf-8'))
            kept = [m for m in previous.get('models', []) if m.get('model') not in job['models']]
        manifest = {'binding': {'id': binding['id'], 'version': binding['version']},
                    'exportedAt': now(), 'source': job['file'], 'models': kept + exported}
        _write_json(manifest_path, manifest)
        runtime = deploy.tensorrt_runtime(binding, root)
        if runtime is None:   # 还没把工位绑定的所有模型都转完：保留现状，等后续下发再切
            done = {m['model'] for m in manifest['models']}
            missing = sorted({name for name, spec in binding['models'].items() if spec['kind'] in TASKS} - done)
            job.update(state='partial', progress=1.0, finishedAt=now(), missing=missing)
            _save(store, station_id, job, append=True)
            _announce(live, station_id, job, f"还缺模型 {missing}，工位继续使用现有引擎")
            return job
        station = stations.load(station_id, configs)
        stations.save({**station, 'runtime': {**stations.runtime(station), **runtime}}, configs)
        store.add_deployment(station_id, 'model', station['deploy'], job['by'],
                             f"engine: {', '.join(job['models'])}")
        job.update(state='done', progress=1.0, finishedAt=now(), engines=runtime['engines'])
        _save(store, station_id, job, append=True)
        _announce(live, station_id, job, f"转换完成，已切换到 {len(runtime['engines'])} 个引擎")
        if live is not None:
            live.reload(station_id)
    except Exception as error:   # 上报即可，旧 engine 继续用
        job.update(state='failed', finishedAt=now(), error=f'{type(error).__name__}: {error}')
        _save(store, station_id, job, append=True)
        _announce(live, station_id, job, f"转换失败：{job['error']}；继续使用旧 engine")
        log.debug('模型转换失败 %s', job['id'], exc_info=True)
    return job


def receive(store, station_id, data, configs=edge.core.config.CONFIG_ROOT, root=ROOT, live=None, exporter=None,
            wait=False):
    """接收一个 .pt（base64 传输）+ sha256；指纹必须已在工位绑定里登记。

    参数：store 数据存储；station_id 工位；data 含 sha256、filename、contentBase64、by，
    可选 note；configs 配置根；root 工程根；live 运行时管理器；exporter 导出函数；
    wait True 时同步导出（测试用），否则起后台线程导出。
    返回：转换任务 job（state 从 queued 开始）。
    异常：没填操作人、sha256 或文件名格式不对、base64 无效、收到的内容与 sha256 不符、
    或绑定里查不到这个指纹时抛 ValueError——此时不落盘也不排队。
    指纹必须在绑定里先登记（先下发引用它的绑定版本），这样模型不会挂错工位。
    """
    stations.load(station_id, configs)
    by = str(data.get('by') or '').strip()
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
    _, binding = stations.published(stations.load(station_id, configs), configs)
    models = [name for name, spec in binding['models'].items() if spec.get('sha256') == sha]
    if not models:
        raise ValueError(f'工位绑定 {binding["id"]} v{binding["version"]} 里没有指纹 {sha} 的模型，请先下发引用它的绑定版本')
    path = Path(root) / 'models' / 'pt' / 'dispatch' / sha / filename
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    job = {'id': f'{station_id}-{datetime.datetime.now().strftime("%Y%m%d-%H%M%S")}-{secrets.token_hex(2)}',
           'state': 'queued', 'progress': 0.0, 'sha256': sha, 'file': path.relative_to(root).as_posix(),
           'models': models, 'binding': {'id': binding['id'], 'version': binding['version']},
           'by': by, 'note': str(data.get('note') or '').strip() or None, 'receivedAt': now()}
    _save(store, station_id, job, append=True)
    log.info('%s 收到模型 %s（%s），排队转换 %s', station_id, filename, sha[:12], models)
    if wait:
        return convert(store, station_id, job, binding, configs, root, live, exporter)
    threading.Thread(target=convert, name=f'export-{job["id"]}', daemon=True,
                     args=(store, station_id, job, binding, configs, root, live, exporter)).start()
    return job
