"""检查边缘机（AGX Orin）是否具备作业侧所需的环境，逐项打印一行结果。

    python deploy/orin/check_env.py

只读检查：不安装、不修改任何东西；缺失必需项时以退出码 1 结束。
依赖 /etc/nv_tegra_release、gst-inspect-1.0 与 Python 里的 cv2／torch／tensorrt／
ultralytics／mediapipe／fastapi／uvicorn，导入失败即按该项检查失败处理。
边界：只说明装没装、能不能硬解，不评估识别精度，也不读改配置与判定。
"""
import importlib
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

# L4T 主版本 → JetPack 版本线（NVIDIA 发布表）；同一版本线内还有不同的小版本。
L4T_TO_JETPACK = {'35': '5.1.x', '36': '6.x'}


def parse_tegra_release(text):
    """从 /etc/nv_tegra_release 的文本解析 L4T 版本与 JetPack 版本线。

    text 形如 '# R36 (release), REVISION: 3.0, ...'；解析不到时返回 (None, None)，
    主版本不在发布表里时版本线给"未知（不是 JetPack 5/6）"。
    """
    m = re.search(r'R(\d+)\s*\(release\),\s*REVISION:\s*([\d.]+)', text or '')
    if not m:
        return None, None
    return f'{m.group(1)}.{m.group(2)}', L4T_TO_JETPACK.get(m.group(1), '未知（不是 JetPack 5/6）')


def gstreamer_in_opencv(build_info):
    """判断 OpenCV 的构建信息里是否带 GStreamer。

    build_info 为 cv2.getBuildInformation() 的文本；找不到 GStreamer 行或值为 NO 都算没有。
    """
    line = next((x for x in build_info.splitlines() if 'GStreamer' in x), '')
    return 'YES' in line


def check(name, required, probe):
    """执行一项探测，并整理成 {name, ok, required, detail}。

    probe 抛异常时不中断，只把 ok 记为 False 并在 detail 里写异常类型与消息，后面的检查照常跑。
    """
    try:
        ok, detail = probe()
    except Exception as error:   # 记录失败，不要中断后面的检查
        ok, detail = False, f'{type(error).__name__}: {error}'
    return {'name': name, 'ok': bool(ok), 'required': required, 'detail': detail}


def probes():
    """按展示顺序返回全部检查项。

    判定标准：JetPack 看 L4T 版本线在发布表里；Python ≥ 3.8；OpenCV 构建信息带 GStreamer
    （pip 版通常没有）；gst-inspect-1.0 能查到 nvv4l2decoder；torch.cuda 可用；
    tensorrt 以及 ultralytics／mediapipe／fastapi／uvicorn 能导入。
    """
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
    """打印每项检查结果；有必需项缺失时打印缺失清单并以退出码 1 结束，全齐则提示环境齐全。"""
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
