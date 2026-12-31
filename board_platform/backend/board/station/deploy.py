"""接收 PC 下发的工位与已发布版本（工艺、工位绑定），落到本机 config。

PC 负责编排与发布；看板只显示 Orin 实际上线的版本，但要先有工位配置才能在页面上
列出工位、拿到上线版本。下发内容与发往 Orin 的相同：版本文件只增不改，写完再用本
地的工位校验过一遍；已有工位只更新上线指针，不覆盖现场自己的视频源与运行参数。
"""
import json

from board.core import config as core_config
from board.station import stations


def bundle(data):
    """检查下发内容，返回 (工艺, 工位绑定)；不合法就不落地。"""
    pair = []
    for name, key in (('工艺', 'recipe'), ('工位绑定', 'binding')):
        config = data.get(key)
        if not isinstance(config, dict) or not core_config.SAFE_ID.fullmatch(str(config.get('id') or '')) \
                or type(config.get('version')) is not int or config['version'] < 1:
            raise ValueError(f'{name}要下发完整内容与正整数版本')
        pair.append(config)
    if not isinstance(pair[0].get('cards'), list) or not isinstance(pair[1].get('sources'), list) or not pair[1]['sources']:
        raise ValueError('下发内容不完整：工艺要有 cards，工位绑定要有 sources')
    return pair


def write(kind, config, configs=core_config.CONFIG_ROOT):
    """写一个已发布版本；已有同版本时只接受完全相同的内容。"""
    path = core_config.path_of(kind, config['id'], config['version'], configs)
    if path.exists():
        if json.loads(path.read_text(encoding='utf-8')) != config:
            raise ValueError(f'{config["id"]} v{config["version"]} 已存在且内容不同，已发布的版本不能改')
        return {'kind': kind, 'id': config['id'], 'version': config['version'], 'written': False}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as handle:   # 已发布版本只增不改
        handle.write(json.dumps(config, ensure_ascii=False, indent=2) + '\n')
    return {'kind': kind, 'id': config['id'], 'version': config['version'], 'written': True}


def create_station(station_id, data, recipe, binding):
    """按 PC 的工位模板创建看板侧的工位文件；视频源必须由 PC 给出。"""
    supplied = data.get('station') or {}
    if not isinstance(supplied, dict):
        raise ValueError('station 必须是工位配置对象')
    if not isinstance(supplied.get('source'), dict) or not supplied['source']:
        raise ValueError('新工位需要下发 station.source（看板不猜视频源）')
    return {
        'schemaVersion': stations.SCHEMA,
        'id': station_id,
        'name': supplied.get('name') or binding.get('station') or station_id,
        'line': supplied.get('line') or recipe.get('title') or station_id,
        'source': supplied['source'],
        'runtime': supplied.get('runtime') or dict(stations.RUNTIME_DEFAULTS),
        'cycle': supplied.get('cycle') or {'mode': 'kernel_complete', 'idleTimeoutS': 120, 'maxDurationS': None},
        'developmentTrust': supplied.get('developmentTrust', []),
        'shifts': supplied.get('shifts', []),
    }


def receive(station_id, data, configs=core_config.CONFIG_ROOT):
    """接收 PC 下发的工位与版本并保存；工位不存在时按模板创建。"""
    by = str(data.get('by') or '').strip()
    if not by:
        raise ValueError('请填写操作人')
    recipe, binding = bundle(data)
    created = False
    try:
        station = stations.load(station_id, configs)
    except KeyError:
        station = create_station(station_id, data, recipe, binding)
        created = True
    written = [write('recipes', recipe, configs), write('bindings', binding, configs)]
    target = {'recipe': {'id': recipe['id'], 'version': recipe['version']},
              'binding': {'id': binding['id'], 'version': binding['version']}}
    changed = {**station, 'deploy': target}
    supplied = data.get('station') or {}
    if changed.pop('origin', None) and isinstance(supplied, dict):
        # 看板登记的工位从此以 PC 下发为准；名称和产线是登记人自己起的，保留
        changed.update({k: supplied[k] for k in ('runtime', 'cycle', 'developmentTrust', 'shifts') if supplied.get(k)})
    if not created and isinstance(supplied, dict) and isinstance(supplied.get('source'), dict) and supplied['source']:
        # PC 端选中的相机/录像要同步到看板，Orin 离线时看板按它显示视频
        changed['source'] = supplied['source']
    problems = stations.errors(changed, configs)
    if problems:
        raise ValueError('；'.join(problems))
    stations.save(changed, configs)
    return {'written': written, 'station': changed, 'created': created}
