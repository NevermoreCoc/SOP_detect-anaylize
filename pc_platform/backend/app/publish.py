"""Drafts and publishing of recipes and station bindings.

A recipe and its binding are validated together (recognition refers to
objects the binding maps), so publishing takes the changed ones of a pair:
each given draft becomes the next immutable version, validated against the
other's draft or latest published version. Drafts live in platform_data
(not in git); published versions are files under app/ for review
and commit in git.
"""
import copy
import datetime
import json
from pathlib import Path

import app.configs as sop_configs
from app.recognition.recognition_engine import recognition_errors
from app.kernel import recipe_errors

META_KEYS = ('version', 'published')


def atoms(configs=sop_configs.CONFIG_ROOT):
    return sop_configs.load_library(configs)['atoms']


def content(config):
    """The config without version and publishing metadata, to tell whether anything changed."""
    return {k: v for k, v in config.items() if k not in META_KEYS}


class Drafts:
    def __init__(self, root):
        self.root = Path(root) / 'drafts'

    def path(self, kind, config_id):
        sop_configs.path_of(kind, config_id, 1)   # validates kind and id
        return self.root / kind / f'{config_id}.json'

    def load(self, kind, config_id):
        path = self.path(kind, config_id)
        if not path.exists():
            raise KeyError(f'{config_id} 的草稿')
        return json.loads(path.read_text(encoding='utf-8'))

    def exists(self, kind, config_id):
        return self.path(kind, config_id).exists()

    def save(self, kind, config_id, data):
        if not isinstance(data, dict) or data.get('id') != config_id:
            raise ValueError('草稿内容的标识必须与地址一致')
        path = self.path(kind, config_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        tmp.replace(path)
        return {'kind': kind, 'id': config_id, 'savedAt': datetime.datetime.now().isoformat(timespec='seconds')}

    def delete(self, kind, config_id):
        path = self.path(kind, config_id)
        if path.exists():
            path.unlink()


def validate_pair(recipe, binding, configs=sop_configs.CONFIG_ROOT):
    """(errors, warnings) for a recipe with its station binding, including recognition."""
    errors = recipe_errors(recipe, binding, atoms(configs))
    if errors:
        return errors, []
    return recognition_errors(recipe, binding)


def _latest(kind, config_id, configs):
    try:
        return sop_configs.load(kind, config_id, None, configs)
    except ValueError:
        return None   # a new id has no published version yet


def publish(recipe=None, binding=None, by='', drafts=None, configs=sop_configs.CONFIG_ROOT):
    """Publish the given drafts as new versions after validating the pair; returns what was written."""
    if not str(by).strip():
        raise ValueError('需要填写发布人')
    if recipe is None and binding is None:
        raise ValueError('没有要发布的内容')
    if binding is not None and recipe is not None and binding.get('recipeId') != recipe.get('id'):
        raise ValueError('工位绑定不属于该工艺')
    recipe_id = recipe['id'] if recipe is not None else binding.get('recipeId')
    pair_recipe = recipe if recipe is not None else _latest('recipes', recipe_id, configs)
    if pair_recipe is None:
        raise ValueError(f'工艺 {recipe_id} 还没有已发布版本，需与工位绑定一起发布')
    # A recipe published alone must stay valid with every published binding of it.
    targets = [binding] if binding is not None else [
        sop_configs.load('bindings', b['id'], None, configs) for b in sop_configs.catalog(configs)['bindings']
        if b['recipeId'] == recipe_id]
    if not targets:
        raise ValueError(f'工艺 {recipe_id} 没有任何工位绑定，无法校验识别配置')
    errors, warnings = [], []
    for b in targets:
        found, notes = validate_pair(pair_recipe, b, configs)
        prefix = '' if len(targets) == 1 else f'[{b["id"]}] '
        errors += [prefix + e for e in found]
        warnings += [prefix + w for w in notes]
    if errors:
        raise ValueError('不能发布：' + '；'.join(errors))
    written = []
    now = datetime.datetime.now().isoformat(timespec='seconds')
    plan = []
    for kind, config in (('recipes', recipe), ('bindings', binding)):
        if config is None:
            continue
        latest = _latest(kind, config['id'], configs)
        if latest is not None and content(latest) == content(config):
            raise ValueError(f'{config["id"]} 与已发布的 v{latest["version"]} 相同，没有改动可发布')
        plan.append((kind, config, latest))
    for kind, config, latest in plan:
        version = (latest['version'] if latest else 0) + 1
        data = copy.deepcopy(config)
        data['version'] = version
        data['published'] = {'by': str(by).strip(), 'at': now, 'basedOn': latest['version'] if latest else None}
        path = sop_configs.path_of(kind, config['id'], version, configs).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8', newline='\n') as handle:   # never overwrite a published version
            handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
        if drafts is not None:
            drafts.delete(kind, config['id'])
        written.append({'kind': kind, 'id': config['id'], 'version': version,
                        'path': path.relative_to(sop_configs.ROOT).as_posix() if path.is_relative_to(sop_configs.ROOT)
                        else str(path)})
    return {'written': written, 'warnings': warnings}
