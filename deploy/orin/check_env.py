"""Check an edge box (AGX Orin) for what the operations side needs; prints one line per item.

    python deploy/orin/check_env.py

Nothing is installed or changed. Exit code 1 when a required item is missing.
"""
import importlib
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

# L4T major release → JetPack line (NVIDIA's release table). Minor versions differ inside a line.
L4T_TO_JETPACK = {'35': '5.1.x', '36': '6.x'}


def parse_tegra_release(text):
    """L4T version and JetPack line from /etc/nv_tegra_release, e.g. '# R36 (release), REVISION: 3.0, ...'."""
    m = re.search(r'R(\d+)\s*\(release\),\s*REVISION:\s*([\d.]+)', text or '')
    if not m:
        return None, None
    return f'{m.group(1)}.{m.group(2)}', L4T_TO_JETPACK.get(m.group(1), '未知（不是 JetPack 5/6）')


def gstreamer_in_opencv(build_info):
    line = next((x for x in build_info.splitlines() if 'GStreamer' in x), '')
    return 'YES' in line


def check(name, required, probe):
    try:
        ok, detail = probe()
    except Exception as error:   # report, don't stop the remaining checks
        ok, detail = False, f'{type(error).__name__}: {error}'
    return {'name': name, 'ok': bool(ok), 'required': required, 'detail': detail}


def probes():
    def jetpack():
        path = Path('/etc/nv_tegra_release')
        if not path.exists():
            return False, f'不是 Jetson（{platform.machine()}）'
        l4t, line = parse_tegra_release(path.read_text())
        return line in L4T_TO_JETPACK.values(), f'L4T {l4t} → JetPack {line}'

    def python():
        v = sys.version_info
        return v >= (3, 8), f'{v.major}.{v.minor}.{v.micro}（JetPack 6 为 3.10，JetPack 5 为 3.8）'

    def opencv():
        cv2 = importlib.import_module('cv2')
        gst = gstreamer_in_opencv(cv2.getBuildInformation())
        return gst, f'{cv2.__version__}，GStreamer {"有" if gst else "没有（pip 版 OpenCV 不带，需用 JetPack 自带的）"}，来自 {cv2.__file__}'

    def nvdecoder():
        tool = shutil.which('gst-inspect-1.0')
        if not tool:
            return False, '找不到 gst-inspect-1.0'
        found = subprocess.run([tool, 'nvv4l2decoder'], capture_output=True, text=True, timeout=20).returncode == 0
        return found, 'nvv4l2decoder 可用' if found else '没有 nvv4l2decoder（硬件解码不可用）'

    def torch():
        t = importlib.import_module('torch')
        cuda = t.cuda.is_available()
        return cuda, f'{t.__version__}，CUDA {"可用：" + t.cuda.get_device_name(0) if cuda else "不可用（装成了 CPU 版？）"}'

    def tensorrt():
        trt = importlib.import_module('tensorrt')
        return True, trt.__version__

    def module(name):
        def probe():
            m = importlib.import_module(name)
            return True, getattr(m, '__version__', '已安装')
        return probe

    return [
        check('JetPack', True, jetpack), check('Python', True, python), check('OpenCV + GStreamer', True, opencv),
        check('硬件解码 nvv4l2decoder', True, nvdecoder), check('PyTorch CUDA', True, torch),
        check('TensorRT', True, tensorrt), check('ultralytics', True, module('ultralytics')),
        check('mediapipe', True, module('mediapipe')), check('fastapi', True, module('fastapi')),
        check('uvicorn', True, module('uvicorn')),
    ]


def main():
    results = probes()
    for r in results:
        mark = '✓' if r['ok'] else ('✗' if r['required'] else '·')
        print(f"{mark} {r['name']}: {r['detail']}")
    missing = [r['name'] for r in results if r['required'] and not r['ok']]
    if missing:
        print(f'\n缺少：{"、".join(missing)}。见 deploy/orin/README.md。')
        sys.exit(1)
    print('\n环境齐全。')


if __name__ == '__main__':
    main()
