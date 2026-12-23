"""对比 `.pt` 原始权重与 TensorRT engine 的推理性能（手动运行的基准脚本，不进单测 discover）。

为什么单独放脚本：跑一次要加载模型、卷积引擎、反复推理，属于开发期/部署前的测量工具，
不适合混进 6 秒级的单测；准确结果也依赖 Orin 当前负载与散热状态。

用法（在仓库根目录、conda 环境 orin_py38 下）：
    python tests/bench_pt_vs_engine.py                      # station40 参考绑定的最新版本 + 对应 engine 目录
    python tests/bench_pt_vs_engine.py --runs 30 --warmup 5
    python tests/bench_pt_vs_engine.py --out /tmp/bench --device cuda:0
    python tests/bench_pt_vs_engine.py --frame /tmp/station40.jpg   # 用自己的工位画面

比较口径：同一帧、同一 imgsz、同一个 `YOLO.predict` 调用（含预处理与 NMS），
每个模型先预热再计时；每次计时前后同步 CUDA，避免把异步下发当成推理耗时。
结果写 JSON 与 Markdown 到 tests/benchmarks/（或 --out），文件名带时间戳。
不含 MediaPipe 手部模型：它不是 YOLO，也没有对应的 TensorRT engine。

输入帧：默认取 data/video_registry.json 登记的第一段录像的首帧；读不到时用合成渐变图
并在结果里标注 `synthetic`（合成输入只用于相对比较，不代表现场画面）。
边界：只做性能测量，不改模型、不改判定，也不写 data/ 下的历史登记。
"""
import argparse
import gc
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:          # 直接 python tests/xxx.py 时也能 import edge
    sys.path.insert(0, str(ROOT))

DEFAULT_BINDING = 'oil-tank-station40-reference'


def latest_version(binding_id, root=ROOT):
    """取绑定目录下版本号最大的 vN.json 的 N。异常：目录或版本文件不存在时抛 FileNotFoundError。"""
    folder = Path(root) / 'config' / 'published' / 'bindings' / binding_id
    versions = sorted(int(path.stem[1:]) for path in folder.glob('v*.json') if path.stem[1:].isdigit())
    if not versions:
        raise FileNotFoundError(f'找不到绑定版本：{folder}/vN.json')
    return versions[-1]


def load_binding(binding_id, version=None, root=ROOT):
    """读一份已发布的工位绑定；version 为空取最新版本。返回 (binding, version)。"""
    version = int(version) if version else latest_version(binding_id, root)
    path = Path(root) / 'config' / 'published' / 'bindings' / binding_id / f'v{version}.json'
    return json.loads(path.read_text(encoding='utf-8')), version


def load_manifest(binding_id, version, root=ROOT):
    """读该绑定对应的 engine 清单（export_engines.py 生成）；没有清单返回 None。"""
    path = Path(root) / 'models' / 'engines' / f'{binding_id}-v{version}' / 'manifest.json'
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def engine_paths(manifest, root=ROOT):
    """从清单取 {模型名: engine 路径}；清单里路径是导出时的绝对路径，换机器时回退到同目录同名文件。"""
    found = {}
    binding = (manifest or {}).get('binding', {})
    folder = Path(root) / 'models' / 'engines' / f"{binding.get('id')}-v{binding.get('version')}"
    for item in (manifest or {}).get('models', []):
        recorded = Path(item['engine']) if item.get('engine') else None
        path = recorded if recorded is not None and recorded.exists() else folder / f"{item['model']}.engine"
        found[item['model']] = path
    return found


def sample_frame(registry_path=None, root=ROOT):
    """取一段真实画面当基准输入：登记录像的首帧；读不到返回合成渐变图并标注 synthetic。"""
    import cv2
    registry_path = Path(registry_path or Path(root) / 'data' / 'video_registry.json')
    try:
        registry = json.loads(registry_path.read_text(encoding='utf-8'))
        for entry in registry.get('videos', []):
            video = Path(root) / (entry.get('path') or '')
            if not video.exists():
                continue
            cap = cv2.VideoCapture(str(video))
            ok, frame = cap.read()          # 从头顺序读首帧，不用 seek（HEVC seek 不可靠）
            cap.release()
            if ok and frame is not None:
                return frame, f'{video.relative_to(root)}#首帧'
    except (OSError, ValueError):
        pass
    gradient = np.linspace(0, 255, 1280, dtype=np.uint8)
    synthetic = np.tile(gradient, (720, 1))[..., None].repeat(3, axis=2)
    return synthetic, 'synthetic（合成渐变图，仅用于相对比较）'


def summarize(samples):
    """把多次计时（秒）汇总成毫秒统计与 FPS；空列表返回空字典。"""
    if not samples:
        return {}
    arr = np.asarray(samples, dtype=float)
    return {'runs': int(arr.size), 'meanMs': round(float(arr.mean()) * 1000, 2),
            'p50Ms': round(float(np.percentile(arr, 50)) * 1000, 2),
            'p95Ms': round(float(np.percentile(arr, 95)) * 1000, 2),
            'minMs': round(float(arr.min()) * 1000, 2),
            'fps': round(1.0 / float(arr.mean()), 1)}


def _sync():
    """CUDA 计时前后同步，防止异步推理让计时偏小。"""
    import torch
    if torch.cuda.is_available():
        torch.cuda.synchronize()


def bench_one(name, spec, pt_path, engine_path, frame, args):
    """对单个模型分别跑 pt 与 engine，返回一行结果（含加载耗时、耗时统计与加速比）。"""
    from ultralytics import YOLO
    import torch
    task = 'pose' if spec.get('kind') == 'keypoints' else 'detect'
    predict = spec.get('predict') or {}
    imgsz = int(args.imgsz or predict.get('imgsz') or 640)
    kwargs = {'device': args.device, 'imgsz': imgsz, 'conf': predict.get('conf', 0.25),
              'iou': predict.get('iou', 0.7), 'max_det': predict.get('maxDet', 300), 'verbose': False}
    row = {'model': name, 'kind': spec.get('kind'), 'imgsz': imgsz}
    for label, path in (('pt', pt_path), ('engine', engine_path)):
        if not path or not Path(path).exists():
            row[label] = {'error': f'文件不存在：{path}'}
            continue
        started = time.perf_counter()
        model = YOLO(str(path), task=task)
        model.predict(frame, **kwargs)      # 首次调用才真正反序列化 engine／分配显存
        _sync()
        ready_s = time.perf_counter() - started
        for _ in range(max(0, args.warmup - 1)):
            model.predict(frame, **kwargs)
        _sync()
        samples = []
        for _ in range(args.runs):
            tick = time.perf_counter()
            model.predict(frame, **kwargs)
            _sync()
            samples.append(time.perf_counter() - tick)
        row[label] = {**summarize(samples), 'readyS': round(ready_s, 3), 'path': str(path)}
        del model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    if 'error' not in row.get('pt', {}) and 'error' not in row.get('engine', {}):
        row['speedup'] = round(row['pt']['meanMs'] / row['engine']['meanMs'], 2)
    return row


def environment_meta(args):
    """记录测量环境：模型、GPU、TensorRT、ultralytics 版本与统计口径。"""
    meta = {'device': args.device, 'runs': args.runs, 'warmup': args.warmup,
            'note': '单次 predict 含预处理与 NMS；计时前后同步 CUDA；同一帧、同一 imgsz；'
                    '就绪耗时含首次推理'}
    try:
        import torch
        if torch.cuda.is_available():
            meta['gpu'] = torch.cuda.get_device_name(0)
        meta['torch'] = torch.__version__
    except Exception:       # 只为记录环境，取不到不影响测量
        pass
    try:
        import ultralytics
        meta['ultralytics'] = ultralytics.__version__
    except Exception:
        pass
    try:
        import tensorrt
        meta['tensorrt'] = tensorrt.__version__
    except Exception:
        pass
    return meta


def render_markdown(report):
    """把结果渲染成 Markdown 表格；缺项或加载失败时写“—”。"""
    lines = ['# .pt 与 TensorRT engine 推理性能对比', '',
             f"- 生成时间：{report['generatedAt']}",
             f"- 绑定：{report['binding']}（v{report['bindingVersion']}）",
             f"- 输入帧：{report['input']}",
             f"- 设备：{report.get('gpu') or report['device']}；TensorRT {report.get('tensorrt', '—')}；"
             f"ultralytics {report.get('ultralytics', '—')}",
             f"- 口径：{report['note']}；预热 {report['warmup']} 次、计时 {report['runs']} 次", '',
             '| 模型 | 输入尺寸 | PT 均值 ms | Engine 均值 ms | PT P95 ms | Engine P95 ms | 加速比 | PT FPS | Engine FPS |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']

    def cell(model, key, default='—'):
        value = model.get(key)
        return default if not isinstance(value, dict) or 'error' in value else value

    for row in report['results']:
        pt, engine = cell(row, 'pt'), cell(row, 'engine')
        def fmt(value, field, digits=''):
            return '—' if not isinstance(value, dict) else f"{value[field]:.{digits}f}" if digits else str(value[field])
        lines.append(
            f"| {row['model']} | {row['imgsz']} | {fmt(pt, 'meanMs', '2')} | {fmt(engine, 'meanMs', '2')} | "
            f"{fmt(pt, 'p95Ms', '2')} | {fmt(engine, 'p95Ms', '2')} | "
            f"{row.get('speedup', '—')} | {fmt(pt, 'fps', '1')} | {fmt(engine, 'fps', '1')} |")
        for label in ('pt', 'engine'):
            error = row.get(label, {}).get('error') if isinstance(row.get(label), dict) else None
            if error:
                lines.append(f"| ↳ {label} | | {error} | | | | | | |")
    lines += ['', '### 就绪耗时（构造 + 首次推理，含 engine 反序列化）', '',
              '| 模型 | PT 就绪 s | Engine 就绪 s |', '| --- | --- | --- |']
    for row in report['results']:
        def ready(label):
            value = row.get(label) or {}
            return value.get('readyS', '—') if isinstance(value, dict) and 'error' not in value else '—'
        lines.append(f"| {row['model']} | {ready('pt')} | {ready('engine')} |")
    lines += ['', '> 就绪耗时受加载顺序影响：第一个加载的模型包含 CUDA 上下文初始化，不宜跨模型横向比较。']
    return '\n'.join(lines) + '\n'


def save_report(report, out_dir):
    """把结果同时写 JSON 与 Markdown，返回两个路径；文件名带时间戳避免覆盖历史结果。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    json_path = out / f'pt_vs_engine_{stamp}.json'
    markdown_path = out / f'pt_vs_engine_{stamp}.md'
    with open(json_path, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    with open(markdown_path, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(render_markdown(report))
    return json_path, markdown_path


def main(argv=None):
    """解析参数、跑基准、打印表格并保存结果。返回 0 表示成功。"""
    parser = argparse.ArgumentParser(description='对比 .pt 与 TensorRT engine 的推理性能')
    parser.add_argument('--binding', default=DEFAULT_BINDING,
                        help='工位绑定 id（默认 oil-tank-station40-reference）')
    parser.add_argument('--version', type=int, default=None, help='绑定版本；默认最新')
    parser.add_argument('--frame', default=None, help='基准输入图片；默认取登记录像首帧')
    parser.add_argument('--device', default='cuda:0', help='推理设备（默认 cuda:0）')
    parser.add_argument('--imgsz', type=int, default=None, help='覆盖绑定的输入尺寸；默认按绑定/清单')
    parser.add_argument('--runs', type=int, default=20, help='每个模型的计时次数（默认 20）')
    parser.add_argument('--warmup', type=int, default=3, help='每个模型的预热次数（默认 3）')
    parser.add_argument('--out', default=str(ROOT / 'tests' / 'benchmarks'), help='结果输出目录')
    args = parser.parse_args(argv)

    binding, version = load_binding(args.binding)
    manifest = load_manifest(args.binding, version)
    if manifest is None:
        parser.error(f'找不到 engine 清单：models/engines/{args.binding}-v{version}/manifest.json，'
                     '先运行 deploy/orin/export_engines.py')
    engines = engine_paths(manifest)

    if args.frame:
        import cv2
        frame = cv2.imread(args.frame)
        if frame is None:
            parser.error(f'读不到图片：{args.frame}')
        input_label = str(Path(args.frame).resolve())
    else:
        frame, input_label = sample_frame(root=ROOT)

    results = []
    for name, spec in binding['models'].items():
        if spec.get('kind') == 'hands' or name not in engines:
            continue
        print(f'测量中：{name}（{spec.get("kind")}）…', flush=True)
        results.append(bench_one(name, spec, ROOT / spec['weights'], engines[name], frame, args))

    report = {'generatedAt': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
              'binding': args.binding, 'bindingVersion': version, 'input': input_label,
              **environment_meta(args), 'results': results}
    json_path, markdown_path = save_report(report, args.out)
    print()
    print(render_markdown(report))
    print(f'已保存：{json_path}')
    print(f'已保存：{markdown_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
