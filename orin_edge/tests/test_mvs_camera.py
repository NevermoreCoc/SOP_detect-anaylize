"""海康 USB3 Vision 工业相机的 MVS 封装：设备选择、参数设置、取帧与错误状态。

不连真相机、也不加载 vendor 动态库：SDK 用替身注入，夹具都是合成数据。
"""
import ctypes
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np
from pathlib import Path

from edge.capture import mvs_camera, video_source
from edge.station import stations

BGR8 = 0x02180015
USB3 = 0x00000004
GIGE = 0x00000001


class FakeDeviceList:
    """替身设备列表：EnumDevices 往里塞 nDeviceNum 与 pDeviceInfo。"""

    def __init__(self):
        self.nDeviceNum = 0
        self.pDeviceInfo = []


class FakeFrameOut:
    """替身 MV_FRAME_OUT：取帧时由假相机填 pBufAddr 与 stFrameInfo。"""

    def __init__(self):
        self.pBufAddr = None
        self.stFrameInfo = None


class FakeFloatValue:
    """替身 MVCC_FLOATVALUE。"""

    def __init__(self):
        self.fCurValue = 0.0


class FakeEnumValue:
    """替身 MVCC_ENUMVALUE。"""

    def __init__(self):
        self.nCurValue = 0


def device(serial, model='MV-CS050-10UC', user='', transport='usb'):
    """造一条设备信息；结构贴近 SDK 的 SpecialInfo 分支。"""
    detail = NS(chSerialNumber=serial.encode(), chModelName=model.encode(), chUserDefinedName=user.encode())
    key = 'stUsb3VInfo' if transport == 'usb' else 'stGigEInfo'
    return NS(nTLayerType=USB3 if transport == 'usb' else GIGE, SpecialInfo=NS(**{key: detail}))


class FakeMvCamera:
    """替身 MvCamera：记录调用、按预设返回码与帧内容；类属性供各测试重置。"""

    devices, enum_ret, start_ret, grab_ret = [], 0, 0, 0
    frame, width, height = b'\x10\x20\x30' * 4, 2, 2
    floats, enums = {'ExposureTime': 5000.0, 'Gain': 2.0}, {'ExposureAuto': 0, 'GainAuto': 0}
    calls = []

    def __init__(self):
        self.opened = self.grabbing = False

    @staticmethod
    def MV_CC_EnumDevices(layer, out):
        out.nDeviceNum = len(FakeMvCamera.devices)
        out.pDeviceInfo = [NS(contents=item) for item in FakeMvCamera.devices]
        return FakeMvCamera.enum_ret

    def MV_CC_CreateHandle(self, info):
        self.info = info
        return 0

    def MV_CC_OpenDevice(self, mode, n):
        self.opened = True
        return 0

    def _record(self, name, value):
        FakeMvCamera.calls.append((name, value))
        return 0

    def MV_CC_SetIntValueEx(self, key, value):
        return self._record(key, value)

    def MV_CC_SetEnumValue(self, key, value):
        return self._record(key, value)

    def MV_CC_SetFloatValue(self, key, value):
        return self._record(key, value)

    def MV_CC_SetBoolValue(self, key, value):
        return self._record(key, value)

    def MV_CC_StartGrabbing(self):
        self.grabbing = True
        return FakeMvCamera.start_ret

    def MV_CC_GetImageBuffer(self, out, timeout):
        if FakeMvCamera.grab_ret != 0:
            return FakeMvCamera.grab_ret
        data = FakeMvCamera.frame
        out.stFrameInfo = NS(enPixelType=BGR8, nFrameLen=len(data),
                             nWidth=FakeMvCamera.width, nHeight=FakeMvCamera.height)
        FakeMvCamera._buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        out.pBufAddr = ctypes.addressof(FakeMvCamera._buffer)
        return 0

    def MV_CC_FreeImageBuffer(self, out):
        return 0

    def MV_CC_GetFloatValue(self, key, out):
        out.fCurValue = FakeMvCamera.floats.get(key, 0.0)
        return 0 if key in FakeMvCamera.floats else 0x80000003

    def MV_CC_GetEnumValue(self, key, out):
        out.nCurValue = FakeMvCamera.enums.get(key, 0)
        return 0 if key in FakeMvCamera.enums else 0x80000003

    def MV_CC_StopGrabbing(self):
        self.grabbing = False
        return 0

    def MV_CC_CloseDevice(self):
        self.opened = False
        return 0

    def MV_CC_DestroyHandle(self):
        return 0


def fake_sdk():
    """与 mvs_camera.load_sdk() 返回值同形的替身。"""
    return {'MvCamera': FakeMvCamera, 'MV_CC_DEVICE_INFO_LIST': FakeDeviceList, 'MV_FRAME_OUT': FakeFrameOut,
            'MVCC_FLOATVALUE': FakeFloatValue, 'MVCC_ENUMVALUE': FakeEnumValue,
            'MV_ACCESS_Exclusive': 1, 'MV_GIGE_DEVICE': GIGE, 'MV_USB_DEVICE': USB3, 'BGR8': BGR8}


class MvsCameraTest(unittest.TestCase):
    """MvsCamera 的选择、配置与取帧。"""

    def setUp(self):
        FakeMvCamera.devices = [device('DA9810489')]
        FakeMvCamera.enum_ret = FakeMvCamera.start_ret = FakeMvCamera.grab_ret = 0
        FakeMvCamera.frame, FakeMvCamera.width, FakeMvCamera.height = b'\x10\x20\x30' * 4, 2, 2
        FakeMvCamera.floats = {'ExposureTime': 5000.0, 'Gain': 2.0}
        FakeMvCamera.enums = {'ExposureAuto': 0, 'GainAuto': 0}
        FakeMvCamera.calls = []

    def test_selects_camera_by_serial(self):
        """多台相机时按序列号选中指定那台。"""
        FakeMvCamera.devices = [device('SN-A'), device('SN-B', model='MV-CS016-10UC')]
        cam = mvs_camera.MvsCamera({'serial': 'SN-B'}, sdk=fake_sdk())
        self.assertTrue(cam.isOpened(), cam.error)
        self.assertEqual((cam.model, cam.serial), ('MV-CS016-10UC', 'SN-B'))
        cam.release()
        self.assertFalse(cam.isOpened())

    def test_requires_serial_when_multiple_cameras(self):
        """多台相机又没给序列号时拒绝打开，消息里列出可选项——不猜一台。"""
        FakeMvCamera.devices = [device('SN-A'), device('SN-B')]
        cam = mvs_camera.MvsCamera({}, sdk=fake_sdk())
        self.assertFalse(cam.isOpened())
        self.assertIn('指定序列号', cam.error)
        self.assertIn('SN-A', cam.error)

    def test_single_camera_without_serial(self):
        """只接一台时可以不写序列号。"""
        cam = mvs_camera.MvsCamera({}, sdk=fake_sdk())
        self.assertTrue(cam.isOpened(), cam.error)
        self.assertEqual(cam.serial, 'DA9810489')
        cam.release()

    def test_no_camera_reports_reason(self):
        """没有相机时 isOpened 为 False，原因写进 error，供状态接口与事件展示。"""
        FakeMvCamera.devices = []
        cam = mvs_camera.MvsCamera({}, sdk=fake_sdk())
        self.assertFalse(cam.isOpened())
        self.assertIn('没有发现相机', cam.error)

    def test_sets_only_configured_parameters(self):
        """配置了的 ROI/曝光/增益/帧率才下发；像素格式总是请求 BGR8。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489', 'width': 1280, 'height': 720,
                                    'exposureUs': 5000, 'gain': 2.5, 'fps': 15}, sdk=fake_sdk())
        self.assertTrue(cam.isOpened(), cam.error)
        self.assertIn(('Width', 1280), FakeMvCamera.calls)
        self.assertIn(('Height', 720), FakeMvCamera.calls)
        self.assertIn(('ExposureAuto', 0), FakeMvCamera.calls)
        self.assertIn(('ExposureTime', 5000.0), FakeMvCamera.calls)
        self.assertIn(('GainAuto', 0), FakeMvCamera.calls)
        self.assertIn(('Gain', 2.5), FakeMvCamera.calls)
        self.assertIn(('AcquisitionFrameRateEnable', True), FakeMvCamera.calls)
        self.assertIn(('AcquisitionFrameRate', 15.0), FakeMvCamera.calls)
        self.assertIn(('PixelFormat', BGR8), FakeMvCamera.calls)
        cam.release()

    def test_leaves_parameters_at_camera_default(self):
        """只给序列号时只设置像素格式，其余交给相机默认值。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489'}, sdk=fake_sdk())
        self.assertEqual(FakeMvCamera.calls, [('PixelFormat', BGR8)])
        cam.release()

    def test_auto_modes_skip_fixed_values(self):
        """continuous/once 自动模式只下发模式，不写固定值（固定值会压掉自动拉亮效果）。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489', 'exposureAuto': 'continuous',
                                    'gainAuto': 'once', 'exposureUs': 8000, 'gain': 3}, sdk=fake_sdk())
        self.assertTrue(cam.isOpened(), cam.error)
        self.assertIn(('ExposureAuto', 2), FakeMvCamera.calls)
        self.assertIn(('GainAuto', 1), FakeMvCamera.calls)
        names = [name for name, _ in FakeMvCamera.calls]
        self.assertNotIn('ExposureTime', names)
        self.assertNotIn('Gain', names)
        cam.release()

    def test_auto_off_uses_fixed_values(self):
        """显式 off 时按固定曝光/增益设置，自动模式也一并关掉。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489', 'exposureAuto': 'off', 'exposureUs': 8000,
                                    'gainAuto': 'off', 'gain': 3}, sdk=fake_sdk())
        self.assertTrue(cam.isOpened(), cam.error)
        self.assertIn(('ExposureAuto', 0), FakeMvCamera.calls)
        self.assertIn(('ExposureTime', 8000.0), FakeMvCamera.calls)
        self.assertIn(('GainAuto', 0), FakeMvCamera.calls)
        self.assertIn(('Gain', 3.0), FakeMvCamera.calls)
        cam.release()

    def test_invalid_auto_mode_keeps_camera_closed(self):
        """配置写错自动模式时明确失败并释放句柄，不让半开的相机被当成可用。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489', 'exposureAuto': 'auto'}, sdk=fake_sdk())
        self.assertFalse(cam.isOpened())
        self.assertIn('exposureAuto', cam.error)

    def test_reads_back_settings(self):
        """回读曝光/增益与自动模式，供现场把自动值固化成固定参数。"""
        FakeMvCamera.floats = {'ExposureTime': 12345.0, 'Gain': 4.5}
        FakeMvCamera.enums = {'ExposureAuto': 2, 'GainAuto': 0}
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489'}, sdk=fake_sdk())
        self.assertEqual(cam.settings(), {'exposureUs': 12345.0, 'gain': 4.5,
                                          'exposureAuto': 'continuous', 'gainAuto': 'off'})
        cam.release()

    def test_read_returns_bgr_frame(self):
        """取到帧后按 BGR 三通道还原；返回的数组可写（预览会画框）。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489'}, sdk=fake_sdk())
        ok, frame = cam.read()
        self.assertTrue(ok)
        self.assertEqual(frame.shape, (2, 2, 3))
        self.assertEqual(frame[0, 0].tolist(), [0x10, 0x20, 0x30])
        frame[0, 0] = 0        # 可写，说明不是只读的 bytes 视图
        cam.release()

    def test_timeout_is_recoverable(self):
        """GetImageBuffer 超时不算断开：返回 False 且 recoverable=True，句柄保留。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489'}, sdk=fake_sdk())
        FakeMvCamera.grab_ret = 0x80000007
        ok, frame = cam.read()
        self.assertEqual((ok, frame), (False, None))
        self.assertTrue(cam.recoverable)
        self.assertTrue(cam.isOpened())
        cam.release()

    def test_release_closes_handle(self):
        """release 后句柄为空，重复 release 安全。"""
        cam = mvs_camera.MvsCamera({'serial': 'DA9810489'}, sdk=fake_sdk())
        cam.release()
        cam.release()
        self.assertFalse(cam.isOpened())


class MvsSdkMissingTest(unittest.TestCase):
    """SDK 不存在的机器上，给出可执行的错误信息而不是 ImportError 堆栈。"""

    def test_missing_sdk_reports_path(self):
        with mock.patch.object(mvs_camera, 'SDK_ROOT', Path('/nonexistent/mvs')), \
                mock.patch.object(mvs_camera, '_SDK', None):
            with self.assertRaises(RuntimeError) as caught:
                mvs_camera.load_sdk()
        self.assertIn('MVCAM_SDK_PATH', str(caught.exception))


class MvsConfigTest(unittest.TestCase):
    """工位配置校验：mvs 源的序列号与采集参数。"""

    def test_valid_mvs_source(self):
        self.assertEqual(stations.source_errors({'kind': 'mvs'}), [])
        self.assertEqual(stations.source_errors({'kind': 'mvs', 'serial': 'DA9810489'}), [])
        self.assertEqual(stations.source_errors({'kind': 'mvs', 'width': 1280, 'height': 720,
                                                 'exposureUs': 5000, 'gain': 0, 'fps': 15}), [])
        self.assertEqual(stations.source_errors({'kind': 'mvs', 'exposureAuto': 'continuous',
                                                 'gainAuto': 'off'}), [])

    def test_bad_mvs_fields_rejected(self):
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'serial': '  '}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'width': 0}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'height': '720'}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'exposureUs': 0}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'gain': -1}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'fps': 0}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'exposureAuto': 'auto'}))
        self.assertTrue(stations.source_errors({'kind': 'mvs', 'gainAuto': 'on'}))


class MvsSourceTest(unittest.TestCase):
    """MvsSource 与 open_source：取流进 LatestFrame，分派到 MVS。"""

    def setUp(self):
        FakeMvCamera.devices = [device('DA9810489')]
        FakeMvCamera.enum_ret = FakeMvCamera.start_ret = FakeMvCamera.grab_ret = 0
        FakeMvCamera.frame = np.full((4, 6, 3), 7, np.uint8).tobytes()
        FakeMvCamera.width, FakeMvCamera.height = 6, 4
        FakeMvCamera.floats = {'ExposureTime': 5000.0, 'Gain': 2.0}
        FakeMvCamera.enums = {'ExposureAuto': 0, 'GainAuto': 0}

    def station(self):
        return {'id': 'demo', 'source': {'kind': 'mvs', 'serial': 'DA9810489'}, 'runtime': {'reconnectS': 0.02}}

    def test_streams_frames_and_describes(self):
        """取流线程把 BGR 帧写进 LatestFrame，describe 报告 mvs 与序列号。"""
        source = video_source.MvsSource(
            self.station(), opener=lambda _s: (mvs_camera.MvsCamera(_s, sdk=fake_sdk()), 'mvs'))
        got = source.frame_at_or_after(0.0, timeout=2.0)
        self.assertIsNotNone(got)
        self.assertEqual(got[0].shape, (4, 6, 3))
        describe = source.describe()
        self.assertEqual((describe['kind'], describe['serial']), ('mvs', 'DA9810489'))
        source.close()

    def test_unopenable_camera_keeps_reconnecting(self):
        """没相机时线程不死：状态是 reconnecting，error 带具体原因。"""
        FakeMvCamera.devices = []
        source = video_source.MvsSource(
            self.station(), opener=lambda _s: (mvs_camera.MvsCamera(_s, sdk=fake_sdk()), 'mvs'))
        for _ in range(200):
            if source.state == 'reconnecting':
                break
            import time
            time.sleep(0.01)
        self.assertEqual(source.state, 'reconnecting')
        self.assertIn('没有发现相机', source.error)
        source.close()

    def test_open_source_dispatches_mvs(self):
        with mock.patch.object(video_source, 'MvsSource') as factory:
            result = video_source.open_source(self.station(), '/tmp', {'videos': []}, '/tmp')
            factory.assert_called_once()
            self.assertIs(result, factory.return_value)


if __name__ == '__main__':
    unittest.main()
