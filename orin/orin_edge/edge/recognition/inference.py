"""推理后端选择：Jetson AGX Orin 默认用 TensorRT engine，其他机器退回 models/pt 的 .pt 权重。

职责与位置：edge/runtime/manager.py 装配工位运行时时调用 resolve_runtime，决定本机实际使用的
device 与 engines；本模块不加载模型、不导入 torch（只在检查 CUDA 时延迟导入）。
边界：只做平台与设备选择，不改工位配置；工位配置里的 engines 是 PC 下发 / 本机导出的产物。
"""
import platform
from pathlib import Path


def is_jetson():
    """是不是 Jetson 设备（aarch64 且存在 /etc/nv_tegra_release）。"""
    return platform.machine() == 'aarch64' and Path('/etc/nv_tegra_release').exists()


def cuda_available():
    """本机 PyTorch 能否使用 CUDA；torch 未安装或不可用时返回 False。"""
    try:
        import torch
    except Exception:
        return False
    return bool(torch.cuda.is_available())


def resolve_runtime(settings, jetson=None, cuda=None):
    """按运行平台决定本机推理的 {'device', 'engines', 'accelerator'}。

    settings: 工位配置的 runtime 段（stations.runtime(station)）。
    jetson: 是否 Jetson 设备，缺省按 is_jetson() 判断；测试可注入。
    cuda: 本机 CUDA 是否可用，缺省按 cuda_available() 判断；测试可注入。
    Jetson AGX Orin：保留配置的 device 与 engines（默认 cuda:0 + TensorRT engine），accelerator 为 NPU。
    非 Jetson：配置 device 为 cpu 时用 cpu（engines 清空，CPU 跑不了 engine）；
    配置为 cuda/GPU 序号且本机有 CUDA 时用配置值（accelerator 为 GPU），这时配置里给出的
    engines 也照用——engine 是这台机器自己导出的，只能在本机构建的 TensorRT 版本上用；
    没有 CUDA 就退回 cpu（CPU），engines 一并清空。
    """
    settings = settings or {}
    device = settings.get('device') or 'cuda:0'
    engines = dict(settings.get('engines') or {})
    on_jetson = is_jetson() if jetson is None else bool(jetson)
    if on_jetson:
        return {'device': device, 'engines': engines, 'accelerator': 'NPU'}
    if device == 'cpu':
        return {'device': 'cpu', 'engines': {}, 'accelerator': 'CPU'}
    has_cuda = cuda_available() if cuda is None else bool(cuda)
    if has_cuda:
        return {'device': device, 'engines': engines, 'accelerator': 'GPU'}
    return {'device': 'cpu', 'engines': {}, 'accelerator': 'CPU'}
