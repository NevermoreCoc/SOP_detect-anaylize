"""Export a station binding's YOLO models to TensorRT engines on the edge box itself.

An engine only runs on the GPU and TensorRT version it was built with, so build
it on the Orin, never copy one from another machine. The source weights must
match the fingerprints in the binding. Engines and a manifest go to
outputs/engines/<binding>-v<version>/; the printed `runtime` block goes into the
station config (prototype_sop/stations/<id>.json), and the engine fingerprints
are written into every cycle record.

    python deploy/orin/export_engines.py --station station40
"""
import argparse
import datetime
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from video_registry import file_sha256  # noqa: E402

TASKS = {'detector': 'detect', 'keypoints': 'pose'}


def plan(binding, out_dir):
    """What to export: one entry per YOLO model of the binding (hands stay MediaPipe on the CPU)."""
    entries = []
    for name, spec in binding['models'].items():
        if spec['kind'] not in TASKS:
            continue
        entries.append({'model': name, 'kind': spec['kind'], 'task': TASKS[spec['kind']], 'weights': spec['weights'],
                        'sha256': spec.get('sha256'), 'imgsz': spec.get('predict', {}).get('imgsz', 640),
                        'engine': (Path(out_dir) / f'{name}.engine').as_posix()})
    return entries


def runtime_block(entries, root=ROOT, device='cuda:0'):
    """The station config `runtime` fields that switch these models to the engines."""
    engines = {}
    for e in entries:
        path = Path(e['engine'])
        engines[e['model']] = path.relative_to(root).as_posix() if path.is_absolute() and path.is_relative_to(root) \
            else path.as_posix()
    return {'device': device, 'engines': engines}


def export(entry, half=True, root=ROOT):
    from ultralytics import YOLO
    weights = root / entry['weights']
    if entry['sha256'] and file_sha256(weights) != entry['sha256']:
        raise ValueError(f'{entry["model"]} 的权重与工位绑定登记的指纹不一致：{weights}')
    built = Path(YOLO(str(weights), task=entry['task']).export(format='engine', half=half, imgsz=entry['imgsz'],
                                                                 device=0))
    target = Path(entry['engine'])
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(built), target)
    return {**entry, 'half': half, 'engineSha256': file_sha256(target)}


def main():
    from prototype_sop.board import stations
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--station', required=True, help='工位 id（用其上线的工位绑定）')
    parser.add_argument('--fp32', action='store_true', help='不用 FP16（默认 FP16）')
    parser.add_argument('--dry-run', action='store_true', help='只列出要导出的模型')
    args = parser.parse_args()
    station = stations.load(args.station)
    _, binding = stations.published(station)
    out_dir = ROOT / 'outputs' / 'engines' / f'{binding["id"]}-v{binding["version"]}'
    entries = plan(binding, out_dir)
    for e in entries:
        print(f'{e["model"]}: {e["weights"]} → {e["engine"]}（imgsz {e["imgsz"]}）')
    if args.dry_run:
        return
    import tensorrt
    exported = [export(e, half=not args.fp32) for e in entries]
    manifest = {'binding': {'id': binding['id'], 'version': binding['version']}, 'tensorrt': tensorrt.__version__,
                'exportedAt': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'models': exported}
    (out_dir / 'manifest.json').write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    print('\n把下面的字段合并进工位配置的 runtime：')
    print(json.dumps(runtime_block(entries), ensure_ascii=False, indent=2))
    print(f'MediaPipe 手部模型仍在 CPU 上运行。清单：{out_dir / "manifest.json"}')


if __name__ == '__main__':
    main()
