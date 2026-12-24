"""在看板上登记工位：先建好工位和工位屏，等 Orin 上报、PC 下发。

看板登记只写本机的工位文件（`origin: "board"`），不下发 Orin，也不产生新的工艺版本：上线版本只能从
看板已收到的已发布版本里选。PC 对同一工位标识下发后，以 PC 为准，标记随之去掉，视频源和版本不再能在看板改。
"""
from board.core import config as core_config
from board.station import deploy, stations

ORIGIN = 'board'


def options(videos, configs=core_config.CONFIG_ROOT):
    """新增工位时能选的内容：已收到的工位绑定（连同它所属工艺的各版本）和本机录像。"""
    recipes, pairs = {}, []
    for recipe_id in core_config.ids('recipes', configs):
        for version in reversed(core_config.versions('recipes', recipe_id, configs)):
            recipe = core_config.load('recipes', recipe_id, version, configs)
            recipes.setdefault(recipe_id, []).append(
                {'id': recipe_id, 'version': version, 'title': recipe.get('title') or recipe_id,
                 'steps': len(stations.recipe_steps(recipe))})
    for binding_id in core_config.ids('bindings', configs):
        for version in reversed(core_config.versions('bindings', binding_id, configs)):
            binding = core_config.load('bindings', binding_id, version, configs)
            pairs.append({'id': binding_id, 'version': version, 'station': binding.get('station'),
                          'recipeId': binding.get('recipeId')})
    return {'recipes': [r for group in recipes.values() for r in group], 'bindings': pairs, 'videos': videos}


def registered(station):
    """工位是否只在看板登记过、还没由 PC 下发。"""
    return station.get('origin') == ORIGIN


def _target(data):
    found = {}
    for key, name in (('recipe', '工艺'), ('binding', '工位绑定')):
        chosen = data.get(key)
        if not isinstance(chosen, dict) or not isinstance(chosen.get('id'), str) or type(chosen.get('version')) is not int:
            raise ValueError(f'请选择{name}版本')
        found[key] = {'id': chosen['id'], 'version': chosen['version']}
    return found


def _text(value, name, required=True, limit=60):
    text = str(value or '').strip()
    if (required and not text) or len(text) > limit:
        raise ValueError(f'{name}不能为空，也不能超过 {limit} 个字')
    return text


def create(data, configs=core_config.CONFIG_ROOT):
    """登记一个新工位；标识重复、版本不匹配或视频源不全都不落盘。"""
    station_id = _text(data.get('id'), '工位标识')
    if stations.path_of(station_id, configs).exists():
        raise ValueError(f'工位标识 {station_id} 已经存在')
    target = _target(data)
    recipe = core_config.load('recipes', target['recipe']['id'], target['recipe']['version'], configs)
    binding = core_config.load('bindings', target['binding']['id'], target['binding']['version'], configs)
    supplied = {'name': _text(data.get('name'), '工位名称'), 'line': _text(data.get('line'), '产线', required=False),
                'source': data.get('source')}
    station = {**deploy.create_station(station_id, {'station': supplied}, recipe, binding),
               'deploy': target, 'origin': ORIGIN}
    return _save(station, configs)


def update(station_id, data, configs=core_config.CONFIG_ROOT):
    """改工位名称和产线；只在看板登记过的工位还可以改视频源和版本。"""
    station = stations.load(station_id, configs)
    changed = {**station}
    if 'name' in data:
        changed['name'] = _text(data['name'], '工位名称')
    if 'line' in data:
        changed['line'] = _text(data['line'], '产线', required=False) or station.get('line') or station_id
    if any(key in data for key in ('source', 'recipe', 'binding')):
        if not registered(station):
            raise ValueError('这个工位由 PC 下发，视频源和版本请在工程端修改')
        if 'source' in data:
            changed['source'] = data['source']
        if 'recipe' in data or 'binding' in data:
            changed['deploy'] = _target({**station['deploy'], **data})
    return _save(changed, configs)


def remove(station_id, configs=core_config.CONFIG_ROOT):
    """删除只在看板登记过的工位（登记错时用）；PC 下发的工位不能在看板删。"""
    if not registered(stations.load(station_id, configs)):
        raise ValueError('这个工位由 PC 下发，不能在看板删除')
    stations.path_of(station_id, configs).unlink()


def _save(station, configs):
    problems = stations.errors(station, configs)
    if problems:
        raise ValueError('；'.join(problems))
    return stations.save(station, configs)
