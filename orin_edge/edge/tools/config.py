"""读取已发布的工艺（recipes）与工位绑定（bindings），版本只增不改。

职责：解析 `config/pushed/published/` 下的版本文件并按版本号取用；同时提供共用词表（动作库）读取。
目录约定：`config/pushed/published/recipes/<id>/v<n>.json`、
`config/pushed/published/bindings/<id>/v<n>.json`；共用词表在 `config/pushed/vocabulary.json`，
本机启动参数在 `config/local/.env`。两类配置的约定见 `config/README.md`。
输入输出：入参为配置类型、标识、版本号与可选的配置根（测试沙箱会传自己的根）；出参是已解析的 dict。
边界：只读不写，不做校验发布流程，也不缓存；已发布版本永不修改，改动只能新增版本。
一轮运行在别处保留它所用版本的完整快照。`root` 参数让同一份代码能读沙箱副本。
"""
import json
import re
from pathlib import Path

from edge.tools.paths import ROOT

CONFIG_ROOT = ROOT / 'config'
KINDS = {'recipes': 'pushed/published/recipes', 'bindings': 'pushed/published/bindings'}
VERSION = re.compile(r'v(\d+)\.json')
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')


def _folder(kind, config_id, root=CONFIG_ROOT):
    """配置目录：`<root>/<kind 对应子目录>/<config_id>`。

    kind: 'recipes' 或 'bindings'；config_id: 标识，必须匹配 SAFE_ID，防止路径穿越。
    异常：类型未知或标识非法时抛 ValueError。
    """
    if kind not in KINDS or not SAFE_ID.fullmatch(config_id or ''):
        raise ValueError('无效的配置类型或标识')
    return Path(root) / KINDS[kind] / config_id


def versions(kind, config_id, root=CONFIG_ROOT):
    """已发布的版本号列表，升序；目录里没有合法版本文件时返回空列表。"""
    folder = _folder(kind, config_id, root)
    found = [int(m.group(1)) for p in folder.glob('v*.json') if (m := VERSION.fullmatch(p.name))]
    return sorted(found)


def path_of(kind, config_id, version, root=CONFIG_ROOT):
    """某个已发布版本文件的绝对路径（不检查是否存在）。"""
    return _folder(kind, config_id, root) / f'v{int(version)}.json'


def load(kind, config_id, version=None, root=CONFIG_ROOT):
    """读取一个已发布版本的内容（version 为 None 时取最新版本）。

    返回：解析后的 dict。
    异常：没有已发布版本、指定版本不存在、或文件内的 id／version 与它所在位置不一致时抛 ValueError
    （防止文件被改名或内容被替换）。
    """
    known = versions(kind, config_id, root)
    if not known:
        raise ValueError(f'没有已发布的{"工艺" if kind == "recipes" else "工位绑定"} {config_id}')
    version = known[-1] if version is None else int(version)
    if version not in known:
        raise ValueError(f'{config_id} 没有版本 v{version}')
    data = json.loads(path_of(kind, config_id, version, root).read_text(encoding='utf-8'))
    if data.get('id') != config_id or data.get('version') != version:
        raise ValueError(f'{config_id} v{version} 的文件内容与其位置不一致')
    return data


# ── 共用词表（vocabulary.json）：动作库与识别原语，所有工艺共用，只通过追加增长 ──────────

LIBRARY_PATH = ROOT / 'config/pushed/vocabulary.json'


def library_path(root=CONFIG_ROOT):
    """共用词表文件位置：优先用配置根下 pushed/vocabulary.json（沙箱副本自带一份），否则用项目内的。

    返回：Path。
    """
    local = Path(root) / 'pushed' / 'vocabulary.json'
    return local if local.exists() else LIBRARY_PATH


def load_library(root=CONFIG_ROOT):
    """读取共用词表 JSON（含 atoms 动作库、subjects 对象类型、recognition 识别原语），返回 dict。"""
    return json.loads(library_path(root).read_text(encoding='utf-8'))
