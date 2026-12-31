"""生成“整批工具动作识别”的试跑配置（工位端与看板各一份），用录像在本机看效果。

用途：把工艺草稿、绑定草稿和工具配置拼成一套可加载的配置，写到 --out 指定的新目录；不改仓库里的已发布配置。
输入：检测权重 .pt、一段录像；草稿默认取 tests/data/station40_20261219/。
输出：<out>/edge_config、<out>/board_config，启动时分别用 --configs 指过去。
只用于试跑：阈值是开发默认值，识别能力未验收，不能当正式配置下发。

python edge/tools/prepare_trial.py --weights <权重.pt> --video <录像.mp4> --out <新目录>
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from edge.recognition.batch_actions import recognised_checks  # noqa: E402
from edge.recognition.work_steps import scoped_recipe  # noqa: E402
from edge.station import stations  # noqa: E402

DRAFTS = ROOT / 'tests/data/station40_20261219'
VOCABULARY = ROOT / 'config/pushed/vocabulary.json'
OBJECTS = {   # 画面上要框的对象：标识 → (中文名, 权重里的类别名)
    'tank': ('油箱', 'tank'), 'coupling': ('接头', 'coupling_with_plug'), 'wrench': ('扳手', 'torque_wrench'),
    'drill': ('电动工具', 'shou_zuan'), 'paintCan': ('红漆罐', 'red_paint_can'), 'paintPen': ('漆笔', 'paint_pen'),
    'indicator': ('油位指示器', 'level_indicator')}


def file_sha(path):
    """分块计算文件 sha256，录像较大时不一次读进内存。"""
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def trial_documents(recipe, binding, tools, weights, video, device='cpu'):
    """草稿 → (工艺, 绑定, 工位配置, 未纳入的检查项)。weights、video 都是 (绝对路径, sha256)。"""
    tools = {**tools, 'model': 'parts'}
    trust = tools.pop('developmentTrust', [])
    recipe, skipped = scoped_recipe(recipe, recognised_checks(tools))
    cards = [{**card, 'title': f"{n} · {card['title']}"} for n, card in enumerate(recipe['cards'], 1)]
    recipe = {**recipe, 'cards': cards, 'title': '油箱组件装配（整批试跑）', 'subtitle': '只判工具工序；试跑版，未验收',
              'objects': {k: name for k, (name, _) in OBJECTS.items()}}
    binding = {**binding, 'toolActions': tools,
               'models': {'parts': {'kind': 'detector', 'weights': str(weights[0]), 'sha256': weights[1],
                                    'predict': {'imgsz': 640, 'conf': 0.1, 'iou': 0.5, 'maxDet': 50}}},
               'objects': {k: {'model': 'parts', 'classes': [c], 'instances': 'multiple'} for k, (_, c) in OBJECTS.items()}}
    station = {'schemaVersion': 'sop.station.v1', 'id': 'station40', 'name': '40工位 · 油箱组件（录像试跑）', 'line': '油箱组件',
               'source': {'kind': 'file', 'video': video[1], 'videoPath': str(video[0]), 'loop': True},
               'runtime': {'sampleIntervalS': 0.5, 'judgeEveryS': 1.0, 'device': device, 'engines': {}, 'previewFps': 10,
                           'previewWidth': 960},
               'cycle': {'mode': 'kernel_complete', 'idleTimeoutS': 120, 'maxDurationS': None},
               'developmentTrust': trust, 'shifts': [],
               'deploy': {'recipe': {'id': recipe['id'], 'version': recipe['version']},
                          'binding': {'id': binding['id'], 'version': binding['version']}}}
    return recipe, binding, station, skipped


def write_configs(out, recipe, binding, station):
    """按工位端（pushed/ 下）与看板两种目录结构各写一份，返回 (工位端目录, 看板目录)。"""
    edge, board = out / 'edge_config', out / 'board_config'
    for published, base in ((edge / 'pushed/published', edge / 'pushed'), (board, board)):
        for path, value in ((published / f"recipes/{recipe['id']}/v{recipe['version']}.json", recipe),
                            (published / f"bindings/{binding['id']}/v{binding['version']}.json", binding),
                            (base / f"stations/{station['id']}.json", station)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    shutil.copy(VOCABULARY, edge / 'pushed/vocabulary.json')
    return edge, board


def main():
    """命令行入口：检查输入、写配置，并打印两条启动命令。"""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--weights', type=Path, required=True)
    p.add_argument('--video', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True, help='新目录；已存在就拒绝，避免覆盖')
    p.add_argument('--drafts', type=Path, default=DRAFTS)
    p.add_argument('--device', default='cpu')
    a = p.parse_args()
    for path in (a.weights, a.video):
        if not path.is_file():
            p.error(f'找不到文件：{path}')
    if a.out.exists():
        p.error(f'{a.out} 已存在，请换一个新目录')
    load = lambda name: json.loads((a.drafts / name).read_text(encoding='utf-8'))   # noqa: E731
    recipe, binding, station, skipped = trial_documents(
        load('recipe.draft.json'), load('binding.draft.json'), load('tool_actions.dev.json'),
        (a.weights.resolve(), file_sha(a.weights)), (a.video.resolve(), file_sha(a.video)), a.device)
    out = a.out.resolve()
    edge, board = write_configs(out, recipe, binding, station)
    problems = stations.errors(station, edge)
    if problems:
        sys.exit('配置有问题：\n' + '\n'.join(map(str, problems)))
    print('未纳入判定（还不能识别）：', '、'.join(skipped))
    print('先启动看板（在 board_platform/ 下）：')
    print(f'  python serve.py --host 127.0.0.1 --port 8770 --configs "{board}" --data "{out / "board_data"}"')
    print('再启动工位端（在 orin_edge/ 下，另开一个窗口）：')
    print(f'  python serve.py --host 127.0.0.1 --port 8781 --configs "{edge}" --data "{out / "edge_data"}"'
          ' --board-url http://127.0.0.1:8770 --autostart station40')


if __name__ == '__main__':
    main()
