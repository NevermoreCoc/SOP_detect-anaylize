"""工单与操作员：PC 下发工单，Orin 本地持久化并据此切换 SOP 与模型版本。

设计（设计.md 4.1）：工单带工单编号、产品型号、批次、装配顺序，以及绑定的工艺
版本与工位绑定（模型）版本；Orin 加载工单后切换对应 SOP 和检测模型。断网时工单
在本地，换型只改本地已发布版本的指针，不依赖 PC。

文件都在 platform_data/stations/<工位>/ 下：
  workorder.json    当前生效的工单（只保留最新一张）
  workorders.jsonl  每次激活的流水（只追加）
  operator.json     当前在岗的操作员

激活时只接受本机已发布的版本；没给版本就沿用当前上线版本。版本切换会重启实时
运行时，进行中的轮按未结束处理（不写轮记录），与“上线版本只增不改”的约定一致。
"""
import datetime
import json
import threading

import edge.core.config
from edge.station import deploy, stations
from edge.records.cycles import append_line
from edge.storage import read_json, read_jsonl
SCHEMA = 'sop.workorder.v1'
LOCK = threading.Lock()      # 工单／操作员文件的写入互斥，避免接口并发时写坏 JSON


def now():
    """当前墙上时间，带时区的 ISO 字符串（秒精度），作为记录里的时间戳。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def _path(store, station_id, name):
    """工位数据目录下的某个文件名，拼成完整路径。"""
    return store.station_dir(station_id) / name


def _write_json(path, data):
    """原子写 JSON：先写 .tmp 再替换，避免中途失败留下半个文件让读侧解析不了。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def current(store, station_id):
    """当前生效的工单；还没下发过则为 None（不编造工单号）。"""
    path = _path(store, station_id, 'workorder.json')
    return read_json(path) if path.exists() else None


def history(store, station_id, limit=None):
    """工单激活流水，按时间顺序；limit 只取最后几条。"""
    records = read_jsonl(_path(store, station_id, 'workorders.jsonl'))
    return records[-limit:] if limit else records


def operator(store, station_id):
    """当前在岗的操作员；没人登记则为 None。"""
    path = _path(store, station_id, 'operator.json')
    return read_json(path) if path.exists() else None


def set_operator(store, station_id, data, configs=edge.core.config.CONFIG_ROOT):
    """登记在岗操作员（编号必填，姓名可选），之后每轮记录都会带上他。

    参数：store 数据存储；station_id 工位；data 含 id、可选 name / by；configs 配置根。
    返回：写入的操作员记录（含 setAt 时间）。
    异常：工位不存在（stations.load 抛 KeyError）或没填编号时抛 ValueError。
    """
    stations.load(station_id, configs)
    ident = str(data.get('id') or '').strip()
    if not ident:
        raise ValueError('请填写操作员编号')
    name = str(data.get('name') or '').strip() or None
    record = {'id': ident, 'name': name, 'setAt': now(), 'by': str(data.get('by') or '').strip() or None}
    with LOCK:
        _write_json(_path(store, station_id, 'operator.json'), record)
    return record


def _version(data, key, label):
    """从工单里取一个版本指针（只留 id 与正整数 version）。

    异常：缺对象、id 不合法或版本不是正整数时抛 ValueError，报错里带上 label（工艺／工位绑定）。
    只留指针不留内容：工单引用本机已发布的版本，不把配置本身塞进工单。
    """
    spec = data.get(key)
    if not isinstance(spec, dict) or not edge.core.config.SAFE_ID.fullmatch(str(spec.get('id') or '')) \
            or type(spec.get('version')) is not int or spec['version'] < 1:
        raise ValueError(f'{label}要提供 id 与正整数 version')
    return {'id': str(spec['id']), 'version': spec['version']}


def activate(store, station_id, data, configs=edge.core.config.CONFIG_ROOT, live=None):
    """激活一张工单：记下来；给了版本就把工位切到那些版本上。

    参数：store 数据存储；station_id 工位；data 工单内容（number、by 必填，可带 product、
    batch、sequence、recipe/binding、note）；configs 配置根；live 运行时管理器，给了就重载。
    返回：写入的工单记录。
    异常：没填编号或操作人、recipe 与 binding 只给了一个、引用的版本本机没发布、
    绑定与工艺不配套、或切换后工位配置不合法时抛 ValueError。
    版本必须是本机已发布的版本——工单从不携带配置内容，断网时边缘端才能照旧运行。
    """
    station = stations.load(station_id, configs)
    number = str(data.get('number') or '').strip()
    if not number:
        raise ValueError('请填写工单编号')
    by = str(data.get('by') or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    has_recipe, has_binding = data.get('recipe') is not None, data.get('binding') is not None
    if has_recipe != has_binding:
        raise ValueError('工单的 recipe 与 binding 要成对给出')
    changed = station
    if has_recipe:
        target = {'recipe': _version(data, 'recipe', '工艺'), 'binding': _version(data, 'binding', '工位绑定')}
        recipe = edge.core.config.load('recipes', target['recipe']['id'], target['recipe']['version'], configs)
        binding = edge.core.config.load('bindings', target['binding']['id'], target['binding']['version'], configs)
        if binding.get('recipeId') and binding['recipeId'] != recipe['id']:
            raise ValueError(f'工位绑定 {binding["id"]} 属于工艺 {binding["recipeId"]}，与工单工艺 {recipe["id"]} 不符')
        changed = {**station, 'deploy': target}
        local = deploy.tensorrt_runtime(binding)
        if local:
            changed['runtime'] = {**stations.runtime(station), **local}
        problems = stations.errors(changed, configs)
        if problems:
            raise ValueError('；'.join(problems))
    sequence = data.get('sequence')
    if sequence is not None and (not isinstance(sequence, list) or not all(isinstance(x, str) for x in sequence)):
        raise ValueError('sequence 必须是检查项编号的数组')
    record = {
        'schemaVersion': SCHEMA, 'number': number, 'product': data.get('product') or None,
        'batch': data.get('batch') or None, 'sequence': sequence,
        'recipe': changed['deploy']['recipe'], 'binding': changed['deploy']['binding'],
        'by': by, 'note': str(data.get('note') or '').strip() or None, 'activatedAt': now(),
    }
    with LOCK:
        _write_json(_path(store, station_id, 'workorder.json'), record)
        append_line(_path(store, station_id, 'workorders.jsonl'), record)
    if changed is not station:
        stations.save(changed, configs)
        store.add_deployment(station_id, 'workorder', changed['deploy'], by, f'工单 {number}')
        if live is not None:
            live.reload(station_id)
    return record
