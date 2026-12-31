"""删除已上传的模型：确认没有对象在用之后，同时删掉各台边缘端与 PC 上的权重、engine 与记录。

职责与位置：模型页的“删除”调用这里。占用检查看“每个工位绑定的最新已发布版本”和“所有工位绑定草稿”，
因为这两种状态代表正在用或马上要用；更早的已发布版本只是历史，不再阻止删除。
删除顺序是先删各台边缘端、再删 PC 权重：任何一台边缘端删不掉就整体失败并保留 PC 文件，
避免“PC 上没有、边缘端上还在”的半删状态。
边界：只删上传目录 outputs/uploads/<名称>/ 下的模型；训练产物请到训练任务里处理。
"""
import json
import shutil
from pathlib import Path

from app.models import dispatch as model_dispatch
from app.models import notes as model_notes
from app.models import registry as model_registry
from app.protocol import delete as http_delete


def uses(binding, sha, weights):
    """绑定里哪些对象在用这个模型：[(对象 id, 位置名)]。

    以权重路径为准：绑定登记的是具体文件，删掉这个文件才会真的影响它。只有当位置没登记
    路径时才退回比指纹——内容相同的另一份拷贝不算被占用，删掉那份拷贝不影响任何工位。
    """
    slots = {slot for slot, spec in (binding.get('models') or {}).items()
             if (weights and spec.get('weights') == weights)
             or (sha and not spec.get('weights') and spec.get('sha256') == sha)}
    return [(object_id, spec.get('model')) for object_id, spec in (binding.get('objects') or {}).items()
            if spec.get('model') in slots or spec.get('keypoints') in slots]


def in_use(configs, data_root, sha, weights=''):
    """还在用这个模型的对象：[{'source', 'name', 'object'}]。

    source 是 published（每个工位绑定的最新已发布版本）或 draft（任一工位绑定草稿）；
    name 是绑定标识（发布版带 v 版本号）。模型页直接展示这份清单，删除时也用它拦。
    """
    found = []
    binding_dir = Path(configs) / 'bindings'
    for folder in sorted(binding_dir.glob('*')) if binding_dir.is_dir() else []:
        versions = sorted(folder.glob('v*.json'), key=lambda p: int(p.stem[1:]))
        if not versions:
            continue
        path = versions[-1]      # 只看最新版本：旧版本不参与运行，也不该永久挡住删除
        try:
            binding = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        name = f'{binding.get("id") or folder.name} v{binding.get("version") or path.stem}'
        binding_id = binding.get('id') or folder.name
        found.extend({'source': 'published', 'name': name, 'binding': binding_id, 'object': object_id}
                     for object_id, _slot in uses(binding, sha, weights))
    draft_dir = Path(data_root) / 'drafts' / 'bindings'
    for path in sorted(draft_dir.glob('*.json')) if draft_dir.is_dir() else []:
        try:
            binding = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        binding_id = binding.get('id') or path.stem
        found.extend({'source': 'draft', 'name': binding_id, 'binding': binding_id, 'object': object_id}
                     for object_id, _slot in uses(binding, sha, weights))
    return found


def release(configs, data_root, weights, object_id, binding_id='', sha='', by=''):
    """解除某个对象对模型的占用：把该对象从用到这份权重的工位绑定里解除映射。

    优先改绑定草稿；该绑定还没有草稿时，基于最新已发布版本建一份草稿（发布并下发后生效）。
    只解除这一个对象：模型位置本身保留，其它对象不受影响。
    参数：configs 配置根；data_root 平台数据目录；weights 模型路径；object_id 对象标识；
    binding_id 可选，只处理这个绑定；sha 可选，用于位置没登记 weights 的旧绑定；by 操作人。
    返回 {'released': [{'binding', 'object', 'name', 'created', 'already'}]}；created 表示这次新建了草稿，
    already 表示草稿里已解除、只剩已发布版本在用（发布并下发后生效）。
    异常：没有找到这个对象对这份权重的占用时抛 ValueError。
    """
    from app.publish import Drafts   # 延迟导入：避免与发布模块互相引用
    weights, object_id = str(weights or '').strip(), str(object_id or '').strip()
    if not weights or not object_id:
        raise ValueError('需要模型路径与对象标识')
    drafts = Drafts(data_root)
    candidates = []
    binding_dir = Path(configs) / 'bindings'
    for folder in sorted(binding_dir.glob('*')) if binding_dir.is_dir() else []:
        versions = sorted(folder.glob('v*.json'), key=lambda p: int(p.stem[1:]))
        if versions:
            candidates.append((folder.name, versions[-1]))
    draft_dir = Path(data_root) / 'drafts' / 'bindings'
    known = {cid for cid, _ in candidates}
    for path in sorted(draft_dir.glob('*.json')) if draft_dir.is_dir() else []:
        if path.stem not in known:
            candidates.append((path.stem, None))
    def matching_slots(binding):
        return {slot for slot, item in (binding.get('models') or {}).items()
                if (weights and item.get('weights') == weights)
                or (sha and not item.get('weights') and item.get('sha256') == sha)}

    def using(binding):
        slots = matching_slots(binding)
        spec = (binding.get('objects') or {}).get(object_id)
        return slots, (spec if isinstance(spec, dict) and (spec.get('model') in slots
                                                            or spec.get('keypoints') in slots) else None)

    released = []
    for cid, latest_path in candidates:
        if binding_id and cid != binding_id:
            continue
        latest = None
        if latest_path is not None:
            try:
                latest = json.loads(latest_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                latest = None
        had_draft = drafts.exists('bindings', cid)
        binding = drafts.load('bindings', cid) if had_draft else latest
        if not isinstance(binding, dict):
            continue
        slots, spec = using(binding)
        if spec is None:
            # 草稿里已经解除、但最新已发布版本还在用：提示发布并下发后生效，不再改草稿。
            if had_draft and latest is not None and using(latest)[1] is not None:
                released.append({'binding': cid, 'object': object_id,
                                 'name': binding.get('id') or cid, 'created': False, 'already': True})
            continue
        if spec.get('model') in slots:
            binding['objects'].pop(object_id, None)
        else:
            spec.pop('keypoints', None)
        drafts.save('bindings', cid, binding)
        released.append({'binding': cid, 'object': object_id, 'name': binding.get('id') or cid,
                         'created': not had_draft})
    if not released:
        raise ValueError(f'没有找到对象 {object_id} 对这份模型的占用（可能已解除）')
    return {'released': released}


def annotate(models, configs, data_root):
    """给 /api/models 的扫描结果补上全平台的使用情况：usage（哪些绑定/草稿的哪个对象在用）与 used。"""
    for model in models:
        model['usage'] = in_use(configs, data_root, model.get('sha256') or '', model.get('path') or '')
        model['used'] = bool(model['usage'])
    return models


def delete(model_root, configs, data_root, weights_path, by='', remover=None, token=None):
    """删除一个模型：占用检查 → 删各台边缘端 → 删 PC 权重目录与记录；返回删除摘要。

    参数：model_root 模型根；configs 配置根（查已发布绑定）；data_root 平台数据目录（草稿与记录）；
    weights_path 模型路径；by 操作人；remover 对端删除函数（测试注入）；token 边缘端访问令牌。
    返回：{'sha256', 'path', 'name', 'edges': 已删除的边缘端地址}。
    异常：权重不存在、还有对象在用、某台边缘端删除失败时抛 ValueError。
    """
    root = Path(model_root)
    raw = str(weights_path or '').strip()
    if raw.lower().endswith('.onnx'):
        candidate = Path(raw) if Path(raw).is_absolute() else root / raw
        if not candidate.is_file():
            raise ValueError(f'找不到 ONNX 文件：{raw}')
        weights = candidate
    else:
        weights = model_dispatch.resolve(model_root, raw)
    rel = weights.relative_to(root).as_posix()
    sha = model_registry.file_sha256(weights)
    busy = in_use(configs, data_root, sha, rel)
    if busy:
        shown = '、'.join(f'{"已发布" if row["source"] == "published" else "草稿"} {row["name"]} 的对象 {row["object"]}'
                          for row in busy[:5])
        more = f' 等 {len(busy)} 处' if len(busy) > 5 else ''
        raise ValueError(f'还有对象在用这个模型（{shown}{more}），请先在“对象与工位”解除这些对象的占用，'
                         f'发布并下发版本后再删除')
    sent = model_dispatch.remotes(sha, data_root)
    done = []
    for url in sent:
        try:
            (remover or _remote_delete)(url, sha, token)
        except ValueError as error:
            raise ValueError(f'{url} 上删除失败：{error}；PC 上的权重已保留，可重试') from error
        done.append(url)
    parts = Path(rel).parts
    canonical = len(parts) == 5 and parts[0] == 'models' and parts[2:] == ('fit', 'weights', 'last.pt')
    if canonical:
        shutil.rmtree(weights.parent.parent.parent)
    else:
        # 手动拷贝进来的权重没有独立目录：只删这个文件与同名的 .onnx/.engine，不动上层目录。
        for suffix in ('.pt', '.onnx', '.engine'):
            sibling = weights.with_suffix(suffix)
            if sibling.is_file():
                sibling.unlink()
    # 介绍与下发记录是按指纹存的：模型根里还有同指纹的另一份权重时留着，
    # 那份拷贝仍然适用同样的介绍与边缘端转换结果。
    if not [m for m in model_registry.scan(configs, model_root)
            if m.get('sha256') == sha and m.get('path') != rel]:
        model_dispatch.forget(sha, data_root)
        model_notes.forget(data_root, sha)
    return {'sha256': sha, 'path': rel, 'name': model_registry.model_name(rel), 'edges': done}


def _remote_delete(url, sha, token=None):
    """让一台边缘端删掉模型库里的这个指纹（权重与 engine）。"""
    return http_delete(f'{url.rstrip("/")}/api/edge/models/{sha}', token=token, timeout=20)
