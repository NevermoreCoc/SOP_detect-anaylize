"""海康机器人 USB3 Vision 工业相机（MV-CS050-10UC 等）的 MVS SDK 封装。

这类相机走 USB3 Vision（GenICam），不是 UVC，`/dev/video*` 与 V4L2 都用不上；
取流必须经海康 MVS SDK。本模块只做“枚举 → 打开 → 取一帧 → 关闭”，对上层暴露
与 OpenCV VideoCapture 相同的 isOpened / read / release 接口，供 video_source.MvsSource 使用。
SDK 位置：环境变量 MVCAM_SDK_PATH（默认 /opt/MVS），Python 封装从其 Samples/<arch>/Python/MvImport
按需导入；SDK 缺失、没插相机、被 MVS 客户端占用都只写进 error，由取流线程按重连节奏重试。
像素格式固定请求 BGR8（SDK 主机侧转换），上层拿到的就是 OpenCV 能直接用的 BGR 帧。
边界：不做识别、不做判定；相机参数只按配置设置，没配的保持相机默认值。
"""
import ctypes
import os
import platform
import sys
from pathlib import Path

import numpy as np

SDK_ROOT = Path(os.environ.get('MVCAM_SDK_PATH') or '/opt/MVS')
ARCH_DIRS = {'aarch64': 'aarch64', 'x86_64': 'x86_64', 'armv7l': 'armhf'}
# GenICam SFNC 的自动曝光／自动增益枚举：Off=0、Once=1、Continuous=2。MVS 的 Python 常量表没导出。
AUTO_MODES = {'off': 0, 'once': 1, 'continuous': 2}

_SDK = None


def _text(field):
    """把 SDK 的 c_ubyte 数组字段转成去掉结尾零的字符串。"""
    return bytes(field).split(b'\0')[0].decode(errors='replace')


def load_sdk():
    """导入并缓存 MVS 的 Python 封装，返回访问 SDK 常量与类的字典。

    异常：SDK 不在默认位置、该架构没有 Python 封装、或动态库加载失败时抛 RuntimeError，
    消息里说明该配哪个环境变量——不让调用方拿到半个可用的 SDK。
    """
    global _SDK
    if _SDK is not None:
        return _SDK
    if not (SDK_ROOT / 'lib').is_dir():
        raise RuntimeError(f'找不到 MVS SDK：{SDK_ROOT}（安装后设置 MVCAM_SDK_PATH）')
    # 封装脚本在 import 时读这两个环境变量定位 libMvCameraControl.so
    os.environ.setdefault('MVCAM_SDK_PATH', str(SDK_ROOT))
    os.environ.setdefault('MVCAM_COMMON_RUNENV', str(SDK_ROOT / 'lib'))
    folder = ARCH_DIRS.get(platform.machine())
    import_dir = SDK_ROOT / 'Samples' / folder / 'Python' / 'MvImport' if folder else None
    if import_dir is None or not (import_dir / 'MvCameraControl_class.py').exists():
        raise RuntimeError(f'MVS SDK 没有适配 {platform.machine()} 的 Python 封装：{SDK_ROOT}/Samples')
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))
    from MvCameraControl_class import MvCamera
    from CameraParams_header import MV_CC_DEVICE_INFO_LIST, MVCC_ENUMVALUE, MVCC_FLOATVALUE, MV_FRAME_OUT
    from CameraParams_const import MV_ACCESS_Exclusive, MV_GIGE_DEVICE, MV_USB_DEVICE
    from PixelType_header import PixelType_Gvsp_BGR8_Packed
    _SDK = {'MvCamera': MvCamera, 'MV_CC_DEVICE_INFO_LIST': MV_CC_DEVICE_INFO_LIST,
            'MVCC_ENUMVALUE': MVCC_ENUMVALUE, 'MVCC_FLOATVALUE': MVCC_FLOATVALUE,
            'MV_FRAME_OUT': MV_FRAME_OUT, 'MV_ACCESS_Exclusive': MV_ACCESS_Exclusive,
            'MV_GIGE_DEVICE': MV_GIGE_DEVICE, 'MV_USB_DEVICE': MV_USB_DEVICE,
            'BGR8': PixelType_Gvsp_BGR8_Packed}
    return _SDK


def devices(sdk):
    """枚举当前可达的相机，返回 [{'serial','model','user','transport','info'}]。

    transport 是 'usb' 或 'gige'；info 是原始设备信息，创建句柄时要用。
    异常：SDK 返回非零错误码时抛 RuntimeError（带错误码），不返回空列表冒充“没有相机”。
    """
    found_list = sdk['MV_CC_DEVICE_INFO_LIST']()
    ret = sdk['MvCamera'].MV_CC_EnumDevices(sdk['MV_GIGE_DEVICE'] | sdk['MV_USB_DEVICE'], found_list)
    if ret != 0:
        raise RuntimeError(f'枚举相机失败（0x{ret:08x}）')
    found = []
    for n in range(found_list.nDeviceNum):
        info = found_list.pDeviceInfo[n].contents
        if info.nTLayerType == sdk['MV_USB_DEVICE']:
            detail, transport = info.SpecialInfo.stUsb3VInfo, 'usb'
        elif info.nTLayerType == sdk['MV_GIGE_DEVICE']:
            detail, transport = info.SpecialInfo.stGigEInfo, 'gige'
        else:
            continue
        found.append({'serial': _text(detail.chSerialNumber), 'model': _text(detail.chModelName),
                      'user': _text(detail.chUserDefinedName), 'transport': transport, 'info': info})
    return found


def select(found, serial=''):
    """按序列号（或用户自定义名）选一台相机；没给序列号时只接受“恰好一台”。

    参数：found devices() 的结果；serial 配置里的序列号，空表示不指定。
    返回：选中的设备记录。异常：没相机、序列号对不上、或不指定却有多台时抛 RuntimeError，
    并把可选项列在消息里——多相机场景绝不猜一台。
    """
    if not found:
        raise RuntimeError('没有发现相机：检查 USB3 线、供电与相机电源')
    wanted = str(serial or '').strip()
    if not wanted:
        if len(found) == 1:
            return found[0]
        options = '、'.join(f"{d['model']}({d['serial']})" for d in found)
        raise RuntimeError(f'发现 {len(found)} 台相机，请在 source.serial 指定序列号：{options}')
    for item in found:
        if wanted in (item['serial'], item['user']):
            return item
    options = '、'.join(f"{d['model']}({d['serial']})" for d in found)
    raise RuntimeError(f'找不到序列号 {wanted} 的相机；当前可用：{options}')


class MvsCamera:
    """一台 MVS 相机的取帧适配器，接口对齐 OpenCV VideoCapture。

    参数：source 工位视频源配置（serial 可选，width/height、exposureUs、gain、fps 可选）；
    sdk load_sdk() 的结果，测试可注入替身。
    取帧失败时不一定都断开：GetImageBuffer 超时属于“暂时没新帧”，置 recoverable=True，
    上层据此继续用同一句柄等下一帧；句柄失效才是真断开（recoverable=False），走重连。
    """

    def __init__(self, source, sdk=None):
        self.source, self.error, self.recoverable = source, None, False
        self.cam, self.model, self.serial, self.sdk = None, None, None, None
        try:
            self.sdk = sdk or load_sdk()
            self._open()
        except Exception as error:      # SDK 缺失、没相机、被占用都交给上层显示，不让线程崩
            self.error = str(error)

    # 打开与配置 -------------------------------------------------------------
    def _open(self):
        """枚举 → 选相机 → 建句柄 → 设参数 → 开始取流；中途失败会释放已建的句柄。"""
        chosen = select(devices(self.sdk), self.source.get('serial', ''))
        self.model, self.serial = chosen['model'], chosen['serial']
        self.cam = self.sdk['MvCamera']()
        ret = self.cam.MV_CC_CreateHandle(chosen['info'])
        if ret != 0:
            self.cam = None
            raise RuntimeError(f'创建相机句柄失败（0x{ret:08x}）')
        ret = self.cam.MV_CC_OpenDevice(self.sdk['MV_ACCESS_Exclusive'], 0)
        if ret != 0:
            self.release()
            raise RuntimeError(f'打开相机失败（0x{ret:08x}）：{self.model} {self.serial}，可能被 MVS 客户端占用')
        try:
            self._configure()
        except Exception:
            self.release()          # 参数不合法或相机不支持时别留下已打开的句柄
            raise
        ret = self.cam.MV_CC_StartGrabbing()
        if ret != 0:
            self.release()
            raise RuntimeError(f'启动取流失败（0x{ret:08x}）')

    def _configure(self):
        """按配置设 ROI、像素格式、曝光、增益与采集帧率；没配的保持相机默认值。

        曝光与增益的优先级：显式给了 exposureAuto／gainAuto 就按它来（off/once/continuous），
        只有 off 时才应用固定值；没给自动模式但给了固定值时，自动关掉再用固定值。
        画面偏暗时先用 continuous 让相机自己拉亮，稳定后在 probe 里回读数值再固化成固定值。
        """
        for key, name in (('width', 'Width'), ('height', 'Height')):
            if self.source.get(key):
                self._check(self.cam.MV_CC_SetIntValueEx(name, int(self.source[key])), name)
        self._check(self.cam.MV_CC_SetEnumValue('PixelFormat', self.sdk['BGR8']),
                    'PixelFormat=BGR8（相机不支持主机侧转 BGR8）')
        self._apply_level('ExposureAuto', 'exposureAuto', 'exposureUs', 'ExposureTime')
        self._apply_level('GainAuto', 'gainAuto', 'gain', 'Gain')
        if self.source.get('fps'):
            self._check(self.cam.MV_CC_SetBoolValue('AcquisitionFrameRateEnable', True),
                        'AcquisitionFrameRateEnable')
            self._check(self.cam.MV_CC_SetFloatValue('AcquisitionFrameRate', float(self.source['fps'])),
                        'AcquisitionFrameRate')

    def _apply_level(self, auto_feature, auto_key, fixed_key, fixed_feature):
        """应用一组自动/固定参数：自动模式显式配置时优先；off 或未配才写固定值。"""
        mode = self.source.get(auto_key)
        fixed = self.source.get(fixed_key)
        if mode is not None:
            if mode not in AUTO_MODES:
                raise ValueError(f'{auto_key} 只支持 {"/".join(AUTO_MODES)}，收到 {mode!r}')
            self._check(self.cam.MV_CC_SetEnumValue(auto_feature, AUTO_MODES[mode]), auto_feature)
            if mode != 'off' or fixed is None:
                return
        elif fixed is None:
            return
        else:
            self._check(self.cam.MV_CC_SetEnumValue(auto_feature, AUTO_MODES['off']), auto_feature)
        self._check(self.cam.MV_CC_SetFloatValue(fixed_feature, float(fixed)), fixed_feature)

    def _check(self, ret, name):
        """SDK 设置失败时抛 RuntimeError，带上功能名与错误码，方便现场排查。"""
        if ret != 0:
            raise RuntimeError(f'设置 {name} 失败（0x{ret:08x}）')

    def settings(self):
        """回读当前曝光/增益与自动模式，供现场调参后固化成固定值；读不到的项不出现在结果里。"""
        if self.cam is None:
            return {}
        values = {}
        for key, feature in (('exposureUs', 'ExposureTime'), ('gain', 'Gain')):
            raw = self.sdk['MVCC_FLOATVALUE']()
            if self.cam.MV_CC_GetFloatValue(feature, raw) == 0:
                values[key] = round(float(raw.fCurValue), 1)
        for key, feature in (('exposureAuto', 'ExposureAuto'), ('gainAuto', 'GainAuto')):
            raw = self.sdk['MVCC_ENUMVALUE']()
            if self.cam.MV_CC_GetEnumValue(feature, raw) == 0:
                values[key] = next((name for name, value in AUTO_MODES.items()
                                    if value == raw.nCurValue), raw.nCurValue)
        return values

    # VideoCapture 兼容接口 --------------------------------------------------
    def isOpened(self):
        """句柄是否已建立；SDK 或相机不可用时为 False，具体原因在 error 里。"""
        return self.cam is not None

    def read(self, timeout_ms=1000):
        """取一帧 BGR 图，返回 (是否成功, 帧 或 None)；超时不算断开，置 recoverable。"""
        if self.cam is None:
            return False, None
        out = self.sdk['MV_FRAME_OUT']()
        ret = self.cam.MV_CC_GetImageBuffer(out, int(timeout_ms))
        if ret != 0:
            self.recoverable = True       # 暂无新帧：保留句柄继续等，不触发重连
            return False, None
        self.recoverable = False
        info = out.stFrameInfo
        if info.enPixelType != self.sdk['BGR8']:
            self.error = f'相机返回了非 BGR8 像素格式 0x{info.enPixelType:x}'
            self.cam.MV_CC_FreeImageBuffer(out)
            return False, None
        try:
            raw = ctypes.string_at(out.pBufAddr, info.nFrameLen)
            frame = np.frombuffer(raw, np.uint8).reshape(info.nHeight, info.nWidth, 3)
        finally:
            self.cam.MV_CC_FreeImageBuffer(out)
        return True, frame.copy()

    def release(self):
        """停流并释放句柄；重复调用安全。"""
        cam, self.cam = self.cam, None
        if cam is None:
            return
        cam.MV_CC_StopGrabbing()
        cam.MV_CC_CloseDevice()
        cam.MV_CC_DestroyHandle()
