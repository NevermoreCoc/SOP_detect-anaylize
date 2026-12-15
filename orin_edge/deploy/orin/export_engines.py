"""在本机（边缘机）把工位绑定里的 YOLO 模型导出成 TensorRT engine。

engine 只能在构建它的 GPU 与 TensorRT 版本上运行，必须在本机现做；源权重须与绑定登记的指纹一致。
engine 与 manifest.json 写到 models/engines/<binding>-v<version>/，打印的 runtime 字段合并进工位配置，
engine 指纹随轮记录落盘。边界：只导出并写清单，不改判定，也不改已发布的工艺／绑定。

    python deploy/orin/export_engines.py --station station40
"""
import argparse
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from edge.station.models import TASKS, export_entry  # noqa: E402
export = export_entry   # 与模型下发走同一个本地转换实现（edge/models.py）


def _relative_to(path, root):
    """兼容 Python 3.8 的 Path.is_relative_to()：path 不在 root 之下时返回 None。"""
    try:
        return path.relative_to(root)
    except ValueError:
        return None


def plan(binding, out_dir):
    """列出该绑定要导出哪些模型，每个 YOLO 模型一条。

    binding 为已发布的工位绑定，out_dir 为 engine 输出目录；kind 不在 TASKS 里的模型（手部走 MediaPipe）跳过。
    只做规划不写文件；sha256 未登记时留 None，imgsz 缺省按绑定的 predict 配置取。
    """
    entries = []
    for name, spec in binding['models'].items():
        if spec['kind'] not in TASKS:
            continue
        entries.append({'model': name, 'kind': spec['kind'], 'task': TASKS[spec['kind']], 'weights': spec['weights'],
                        'sha256': spec.get('sha256'), 'imgsz': spec.get('predict', {}).get('imgsz', 640),
                        'engine': (Path(out_dir) / f'{name}.engine').as_posix()})
    return entries


def runtime_block(entries, root=ROOT, device='cuda:0'):
    """生成工位配置里把这些模型切到 engine 的 runtime 字段。

    entries 为 plan() 的结果；engine 路径在 root 之内时写相对路径，否则原样写绝对路径。
    只拼字段，不检查 engine 是否真的存在。
    """
    engines = {}
    for e in entries:
        path = Path(e['engine'])
        relative = _relative_to(path, root) if path.is_absolute() else None
        engines[e['model']] = relative.as_posix() if relative is not None else path.as_posix()
    return {'device': device, 'engines': engines}


def main():
    """命令行入口：读工位与其上线绑定，列出待导出模型，导出后写 manifest 并打印 runtime 字段。

    --station 必需（用该工位当前上线的绑定）；--dry-run 只列清单不导出；--fp32 关掉 FP16。
    工位／绑定读不到会直接抛异常退出；导出失败时中断，不会写出 manifest。
    """
    from edge.station import stations
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--station', required=True, help='工位 id（用其上线的工位绑定）')
    parser.add_argument('--fp32', action='store_true', help='不用 FP16（默认 FP16）')
    parser.add_argument('--dry-run', action='store_true', help='只列出要导出的模型')
    args = parser.parse_args()
    station = stations.load(args.station)
    _, binding = stations.published(station)
    out_dir = ROOT / 'models' / 'engines' / f'{binding["id"]}-v{binding["version"]}'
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
