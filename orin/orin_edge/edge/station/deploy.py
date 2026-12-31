"""接收 PC 编排、换型的结果并上线：工艺与工位绑定落到边缘端的已发布版本目录。

PC 负责工序编排与换型配置，Orin 负责采集、推理与判定。这里只接收已发布的
版本内容：版本文件只增不改，写完再用本地内核与识别配置校验一遍，然后改写
工位上线指针。下发只是换型的快捷方式，不是运行前提——断网时边缘端继续按
本地已发布的版本判定，PC 恢复后再下发即可。
"""
import json
from pathlib import Path

import edge.tools.config
from edge.tools.paths import ROOT
from edge.judging.kernel import recipe_errors
from edge.recognition.engine import recognition_errors

from edge.station import stations


def validate(recipe, binding, configs=edge.tools.config.CONFIG_ROOT):
    """工艺与工位绑定的校验问题；与 PC 发布时用的是同一套内核和识别校验。

    返回问题字符串列表，空列表表示可用；只校验结构与语义一致性，不改任何文件。
    """
    return recipe_errors(recipe, binding, edge.tools.config.load_library(configs)['atoms']) \
        or recognition_errors(recipe, binding)[0]


def bundle(data, configs=edge.tools.config.CONFIG_ROOT):
    """检查下发内容，返回 (工艺, 工位绑定)；不合法就不落地。

    参数：data 是 PC 下发的 JSON（要有 recipe 与 binding 两个完整对象）；
    configs 配置根。
    异常：缺对象、标识不合法、版本不是正整数、或校验不通过时抛 ValueError，
    此时一个文件都不会写——下发要么整体生效，要么完全不动。
    """
    pair = []
    for name, key in (('工艺', 'recipe'), ('工位绑定', 'binding')):
        config = data.get(key)
        if not isinstance(config, dict) or not edge.tools.config.SAFE_ID.fullmatch(str(config.get('id') or '')) \
                or type(config.get('version')) is not int or config['version'] < 1:
            raise ValueError(f'{name}要下发完整内容与正整数版本')
        pair.append(config)
    recipe, binding = pair
    problems = validate(recipe, binding, configs)
    if problems:
        raise ValueError('不能上线：' + '；'.join(problems))
    return recipe, binding


def write(kind, config, configs=edge.tools.config.CONFIG_ROOT):
    """写一个已发布版本；已有同版本时只接受完全相同的内容。

    参数：kind 'recipes' 或 'bindings'；config 完整版本对象；configs 配置根。
    返回：{'kind', 'id', 'version', 'written'}，written=False 表示该版本已在、内容相同。
    异常：同版本已存在但内容不同时抛 ValueError——已发布版本只增不改，要改就发新版本。
    """
    path = edge.tools.config.path_of(kind, config['id'], config['version'], configs)
    if path.exists():
        if json.loads(path.read_text(encoding='utf-8')) != config:
            raise ValueError(f'{config["id"]} v{config["version"]} 已存在且内容不同，已发布的版本不能改')
        return {'kind': kind, 'id': config['id'], 'version': config['version'], 'written': False}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as handle:   # 已发布版本只增不改
        handle.write(json.dumps(config, ensure_ascii=False, indent=2) + '\n')
    return {'kind': kind, 'id': config['id'], 'version': config['version'], 'written': True}


def tensorrt_runtime(binding, root=ROOT):
    """找本机已有、且模型指纹与这份绑定完全对得上的最新一套 engine。

    参数：binding 工位绑定（models 里带 fingerprint）；root 工程根（引擎在 models/engines 下）。
    返回：{'device': 'cuda:0', 'engines': {模型: 引擎相对路径}}；找不到完整的一套就返回 None，
    调用方据此保留原引擎、把状态标成 partial——不拿缺模型的套件去换生产配置。
    engine 只能在构建它的设备与 TensorRT 版本上用，所以这里只认本机目录里的清单。
    先看按绑定导出的一套；没有再按指纹到独立模型库（models/library/<sha>/<模型名称>/<模型名称>.engine）找——
    PC 上传模型时已经在本机转好 engine，对象选好模型下发绑定后直接复用，不必再传一次权重。
    """
    root = Path(root)
    manifests = (root / 'models' / 'engines').glob(f"{binding['id']}-v*/manifest.json")
    manifests = sorted(manifests, key=lambda p: int(p.parent.name.rsplit('-v', 1)[1]), reverse=True)
    required = {name for name, spec in binding['models'].items() if spec['kind'] in ('detector', 'keypoints')}
    for path in manifests:
        manifest = json.loads(path.read_text(encoding='utf-8'))
        engines = {}
        for item in manifest.get('models', []):
            name = item.get('model')
            spec = binding['models'].get(name, {})
            if name not in required or item.get('sha256') != spec.get('sha256'):
                continue
            engine = path.parent / f'{name}.engine'
            if engine.is_file():
                engines[name] = engine.relative_to(root).as_posix()
        if set(engines) == required:
            return {'device': 'cuda:0', 'engines': engines}
    return library_runtime(binding, root)


def library_runtime(binding, root=ROOT):
    """按指纹在独立模型库里凑齐这套绑定的 engine；缺任何一个都返回 None。

    参数：binding 工位绑定；root 工程根。
    每个模型按绑定里的 predict.imgsz（缺省 640）找同尺寸的 engine：尺寸不符不能复用，
    交给按绑定导出的流程重新生成，避免拿错尺寸的 engine 上线。
    """
    from edge.station import model_library
    root = Path(root)
    required = {name for name, spec in binding['models'].items() if spec['kind'] in ('detector', 'keypoints')}
    if not required:
        return {'device': 'cuda:0', 'engines': {}}
    engines = {}
    for name in required:
        spec = binding['models'][name]
        engine = model_library.engine_for(spec.get('sha256'), (spec.get('predict') or {}).get('imgsz'), root)
        if engine is None:
            return None
        engines[name] = engine.relative_to(root).as_posix()
    return {'device': 'cuda:0', 'engines': engines}


def create_station(station_id, data, recipe, binding):
    """按 PC 下发内容新建工位配置；绝不猜一个含糊的视频源。

    参数：station_id 新工位标识；data 下发内容（可选 station 段）；recipe/binding 已校验的版本。
    返回：新工位配置字典（不含 deploy 指针，由调用方补）。
    异常：station 段不是对象；或者没给 source 而录像登记表里对不上唯一一条录像——
    此时抛 ValueError，让 PC 明确指定视频源，而不是随便挑一个。
    默认值只做结构兜底（轮切分默认按末步完成），业务口径仍由下发内容决定。
    """
    supplied = data.get('station') or {}
    if not isinstance(supplied, dict):
        raise ValueError('station 必须是工位配置对象')
    source = supplied.get('source')
    if source is None:
        from edge.records.videos import load_registry
        source_ids = {s['id'] for s in binding.get('sources', [])}
        registered = [v for v in load_registry()['videos'] if v.get('source') in source_ids]
        if len(registered) != 1:
            raise ValueError('新工位需要在下发内容 station.source 中提供唯一视频源')
        source = {'kind': 'file', 'video': registered[0]['sha256'], 'loop': True}
    return {
        'schemaVersion': stations.SCHEMA,
        'id': station_id,
        'name': supplied.get('name') or binding.get('station') or station_id,
        'line': supplied.get('line') or recipe.get('title') or station_id,
        'source': source,
        'runtime': supplied.get('runtime') or dict(stations.RUNTIME_DEFAULTS),
        'cycle': supplied.get('cycle') or {'mode': 'kernel_complete', 'idleTimeoutS': 120, 'maxDurationS': None},
        'developmentTrust': supplied.get('developmentTrust', []),
        'shifts': supplied.get('shifts', []),
    }


MERGE_FIELDS = ('name', 'line', 'source', 'runtime', 'cycle', 'recording', 'developmentTrust', 'shifts')


def update_station(station, supplied):
    """把 PC 下发的 station 段合并进已有工位配置，只覆盖明确给出的字段。

    参数：station 现有工位配置；supplied 下发内容里的 station 段（None 表示没带）。
    返回：合并后的新字典，不改原对象；id 与 schemaVersion 不参与合并——工位身份由路径决定，
    下发改了身份会与文件名不一致。
    runtime 按字段合并而不是整段替换：PC 一般只改采样节奏，本机的 engines 路径是导出产物，
    不能因为下发没带 engines 就被清空。
    异常：station 段或其中 runtime/source/cycle/recording/developmentTrust/shifts 类型不对时抛 ValueError，
    调用方据此整条拒绝，不落地半套配置。
    """
    if supplied is None:
        return station
    if not isinstance(supplied, dict):
        raise ValueError('station 必须是工位配置对象')
    changed = {**station}
    for key in MERGE_FIELDS:
        value = supplied.get(key)
        if value is None:
            continue
        if key in ('source', 'runtime', 'cycle', 'recording') and not isinstance(value, dict):
            raise ValueError(f'station.{key} 必须是对象')
        if key in ('developmentTrust', 'shifts') and not isinstance(value, list):
            raise ValueError(f'station.{key} 必须是数组')
        if key == 'runtime':
            changed['runtime'] = {**station.get('runtime', {}), **value}
        else:
            changed[key] = value
    return changed


def receive(cycle_store, station_id, data, configs=edge.tools.config.CONFIG_ROOT, live=None):
    """接收 PC 下发的换型结果并上线；工位不存在时自动创建。

    参数：cycle_store 轮记录存储（写 deployments.jsonl）；station_id 工位；
    data 下发内容（by 必填，可带 station / note）；configs 配置根；live 运行时管理器，
    给了就在上线后重载该工位（进行中的轮按未结束处理）。
    返回：{'written': 两次写入结果, 'station': 新配置, 'created': 是否新建, 'updated': 合并的字段}。
    异常：没填操作人、下发内容校验不通过、或改完仍不满足 stations.errors 时抛 ValueError；
    顺序上先写版本文件再写工位指针，中间失败只会留下未被引用的版本，不会让工位指到坏配置。
    已存在的工位也会把 station 段里明确给出的字段合并进本地配置（相机源、轮切分等），
    上线指针始终更新——PC 改了相机源重新下发时，本地文件必须跟着变。
    """
    created = False
    try:
        station = stations.load(station_id, configs)
    except KeyError:
        station = None
        created = True
    by = str(data.get('by') or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    recipe, binding = bundle(data, configs)
    if station is None:
        station = create_station(station_id, data, recipe, binding)
        updated = []
    else:
        supplied = data.get('station')
        station = update_station(station, supplied)
        updated = [k for k in MERGE_FIELDS if isinstance(supplied, dict) and supplied.get(k) is not None]
    written = [write('recipes', recipe, configs), write('bindings', binding, configs)]
    target = {'recipe': {'id': recipe['id'], 'version': recipe['version']},
              'binding': {'id': binding['id'], 'version': binding['version']}}
    changed = {**station, 'deploy': target}
    local_runtime = tensorrt_runtime(binding)
    if local_runtime:
        changed['runtime'] = {**stations.runtime(station), **local_runtime}
    problems = stations.errors(changed, configs)
    if problems:
        raise ValueError('；'.join(problems))
    stations.save(changed, configs)
    cycle_store.add_deployment(station_id, 'receive', target, by, str(data.get('note') or '') or 'PC 下发')
    if live is not None:
        live.reload(station_id)
    return {'written': written, 'station': changed, 'created': created, 'updated': updated}
