"""工位录像：配置校验、限帧、按墙钟切段、逐帧时间、段索引、配额清理、断电补登，以及挂到相机源上。

不连真相机、不用硬件编码器：编码器用替身（往文件里写字节），帧是合成的纯色图，
墙钟时间是构造的数值；只有最后一个用例用 OpenCV 自带编码器真写一小段录像。
"""
import logging
import shutil
import tempfile
import time
import unittest
from collections import namedtuple
from unittest import mock
from pathlib import Path

import numpy as np

from edge.capture import recorder, video_source
from edge.station import deploy, stations

BASE = 1_700_000_000.0          # 10 的整数倍，便于看清切段边界
CONFIG = {'enabled': True, 'fps': 10, 'bitrateKbps': 4000, 'quotaGB': 1}


def frame(width=64, height=48, value=0):
    return np.full((height, width, 3), value, np.uint8)


class FakeWriter:
    """替身编码器：每写一帧往文件追加 100 字节，便于测配额。"""
    opened = []

    def __init__(self, path):
        self.path, self.frames = Path(path), 0
        self.path.write_bytes(b'')
        FakeWriter.opened.append(self)

    def write(self, image):
        self.frames += 1
        with open(self.path, 'ab') as handle:
            handle.write(b'x' * 100)

    def release(self):
        pass


def fake_factory(path, backend, fps, size, bitrate, keyframe):
    return FakeWriter(path), 'fake'


def failing_factory(*args):
    raise RuntimeError('编码器打不开')


def settings(**extra):
    return {**recorder.DEFAULTS, **CONFIG, **extra}


class RecordingConfigTest(unittest.TestCase):
    """recording 段校验：没配就不录；启用时帧率、码率、配额必填，不给默认值。"""

    def test_absent_or_disabled_is_fine(self):
        self.assertEqual(recorder.recording_errors(None), [])
        self.assertEqual(recorder.recording_errors({'enabled': False}), [])
        self.assertIsNone(recorder.recording_settings({'id': 's'}))
        self.assertIsNone(recorder.recording_settings({'id': 's', 'recording': {'enabled': False, 'fps': 10}}))

    def test_enabled_alone_uses_recommended_defaults(self):
        self.assertEqual(recorder.recording_errors({'enabled': True}), [])
        merged = recorder.recording_settings({'id': 's', 'recording': {'enabled': True}})
        self.assertEqual((merged['fps'], merged['width'], merged['bitrateKbps'], merged['quotaGB']), (10, 1224, 4000, 20))
        self.assertIsNone(recorder.recording_settings({'id': 's', 'recording': {'enabled': True, 'width': None}})['width'])

    def test_bad_values_rejected(self):
        for bad in ({'enabled': 'yes'}, {'fps': 0}, {'bitrateKbps': 4000.5}, {'quotaGB': -1}, {'segmentS': 5},
                    {'width': 641}, {'width': 100}, {'backend': 'x264'}, {'dir': ''}, []):
            with self.subTest(bad=bad):
                self.assertTrue(recorder.recording_errors(bad if isinstance(bad, list) else {**CONFIG, **bad}))

    def test_settings_fill_technical_defaults(self):
        merged = recorder.recording_settings({'id': 's', 'recording': CONFIG})
        self.assertEqual(merged['segmentS'], 300)
        self.assertEqual(merged['backend'], 'auto')
        self.assertEqual(merged['width'], 1224)

    def test_station_errors_include_recording(self):
        station = stations.load('station40')
        self.assertTrue(any('recording' in p for p in stations.errors({**station, 'recording': {'enabled': 1}})))

    def test_folder(self):
        station = {'id': 'station40', 'recording': CONFIG}
        self.assertEqual(recorder.recording_folder(station, '/data/stations', root=''),
                         Path('/data/stations') / 'station40' / 'recordings')
        self.assertEqual(recorder.recording_folder(station, '/data/stations', root='/mnt/nvme/SOP_videos'),
                         Path('/mnt/nvme/SOP_videos') / 'station40')

    def test_local_settings_win_over_station_dir(self):
        """录像根目录来自本机 settings；PC 下发里即使带了 dir 也不改变生产路径。"""
        station = {'id': 'station40', 'recording': {**CONFIG, 'dir': '/old/path'}}
        with mock.patch.dict(recorder.SETTINGS['recording'], {'dir': '/mnt/nvme/SOP_videos'}):
            self.assertEqual(recorder.recording_folder(station, '/data/stations'),
                             Path('/mnt/nvme/SOP_videos') / 'station40')

    def test_pc_can_push_recording_section(self):
        station = stations.load('station40')
        merged = deploy.update_station(station, {'recording': CONFIG})
        self.assertEqual(merged['recording'], CONFIG)
        with self.assertRaises(ValueError):
            deploy.update_station(station, {'recording': 'on'})


class HelpersTest(unittest.TestCase):
    def test_output_size_keeps_aspect_and_even(self):
        self.assertEqual(recorder.output_size((2448, 2048), None), (2448, 2048))
        self.assertEqual(recorder.output_size((2448, 2048), 1224), (1224, 1024))
        self.assertEqual(recorder.output_size((1281, 721), None), (1280, 720))
        self.assertEqual(recorder.output_size((640, 480), 1280), (640, 480))

    def test_backend_choice(self):
        self.assertEqual(recorder.choose_backend('auto', True, True), 'gstreamer-nv')
        self.assertEqual(recorder.choose_backend('auto', True, False), 'opencv')
        self.assertEqual(recorder.choose_backend('opencv', True, True), 'opencv')
        with self.assertRaises(RuntimeError):
            recorder.choose_backend('gstreamer-nv', False, True)

    def test_gst_pipeline(self):
        text = recorder.gst_pipeline('/r/a.mkv', 8000, 25)
        self.assertIn('nvv4l2h264enc bitrate=8000000', text)
        self.assertIn('iframeinterval=25', text)
        self.assertIn('idrinterval=25', text)
        self.assertIn('matroskamux', text)
        self.assertIn('location="/r/a.mkv"', text)


class WriterFallbackTest(unittest.TestCase):
    """硬编管线打不开时的取路策略：auto 退回 OpenCV，显式 gstreamer-nv 保持失败可见。"""

    class Writer:
        """替身 VideoWriter：带 nvvidconv 的硬编管线打不开，普通文件路径能打开。"""

        def __init__(self, target, *args):
            text = str(target)
            self.target, self.opened = target, 'nvvidconv' not in text

        def isOpened(self):
            return self.opened

        def release(self):
            pass

    def open_with(self, backend):
        import cv2
        from edge.capture import video_source
        original = cv2.VideoWriter
        cv2.VideoWriter = self.Writer
        try:
            with mock.patch.object(video_source, 'has_gstreamer', return_value=True), \
                    mock.patch.object(video_source, 'is_jetson', return_value=True):
                return recorder.open_writer('/tmp/x.mkv', backend, 10, (640, 360), 4000, 1)
        finally:
            cv2.VideoWriter = original

    def test_auto_falls_back_to_opencv(self):
        """模拟静态 TLS 导致 nvvidconv 缺失：auto 不应让录像整体不可用。"""
        writer, backend = self.open_with('auto')
        self.assertEqual(backend, 'opencv')
        self.assertTrue(writer.isOpened())

    def test_explicit_gstreamer_failure_stays_visible(self):
        """显式要求硬编时不静默降级，报错让部署者去修环境。"""
        with self.assertRaises(RuntimeError):
            self.open_with('gstreamer-nv')


class RecorderTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        FakeWriter.opened = []

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def make(self, factory=fake_factory, **extra):
        return recorder.Recorder('station40', settings(**extra), self.folder, writer_factory=factory)

    def test_offer_limits_to_recording_fps(self):
        """相机 25 帧/秒、录像 10 帧/秒：2 秒内约收 20 帧，不为追赶连收。"""
        rec = self.make()
        for n in range(50):
            rec.offer(frame(), BASE + n * 0.04)
        self.assertIn(rec.queue.qsize(), (20, 21))

    def test_full_queue_drops_and_counts(self):
        rec = self.make()
        for n in range(rec.queue.maxsize + 5):
            rec.offer(frame(), BASE + n * 0.1)
        self.assertEqual(rec.dropped, 5)

    def test_segments_cut_on_wall_clock_boundaries(self):
        """segmentS=10：帧跨过整 10 秒就换一段；索引写清起止、帧数和实际帧率；逐帧时间逐行对上。"""
        rec = self.make(segmentS=10)
        for n in range(150):                       # BASE+5 .. BASE+19.9，跨过 BASE+10
            rec.write(frame(), BASE + 5 + n * 0.1)
        rec.close_segment()
        segments = rec.segments()
        self.assertEqual([s['frameCount'] for s in segments], [50, 100])
        self.assertAlmostEqual(segments[0]['startWall'], BASE + 5)
        self.assertAlmostEqual(segments[1]['startWall'], BASE + 10)
        self.assertAlmostEqual(segments[1]['fps'], 10.0, places=2)
        self.assertEqual(segments[1]['nominalFps'], 10.0)
        self.assertEqual(segments[0]['bytes'], 5000)
        rows = recorder.read_frames(self.folder / segments[1]['frames'])
        self.assertEqual(rows[0], (0, round(BASE + 10, 3)))
        self.assertEqual(len(rows), 100)
        self.assertTrue(segments[0]['file'].startswith('station40_') and segments[0]['file'].endswith('.mkv'))

    def test_resolution_change_starts_new_segment(self):
        rec = self.make()
        rec.write(frame(64, 48), BASE + 1)
        rec.write(frame(32, 24), BASE + 1.1)
        rec.close_segment()
        self.assertEqual([s['size'] for s in rec.segments()], [[64, 48], [32, 24]])

    def test_width_scales_frames(self):
        rec = self.make(width=32)
        rec.write(frame(64, 48), BASE + 1)
        rec.close_segment()
        self.assertEqual(rec.segments()[0]['size'], [32, 24])

    def test_quota_removes_oldest(self):
        """配额约 2.5 段：写满 4 段后只剩最新的 2 段，删除写进索引。"""
        rec = self.make(segmentS=10, quotaGB=2500 / 1024 ** 3)
        for n in range(40):                        # 每段 10 帧 × 100 字节 = 1000 字节
            rec.write(frame(), BASE + n)
        rec.close_segment()
        kept = rec.segments()
        self.assertEqual(len(kept), 2)
        self.assertAlmostEqual(kept[0]['startWall'], BASE + 20)
        self.assertFalse((self.folder / f"{Path(FakeWriter.opened[0].path).name}").exists())
        removed = [r for r in recorder.read_index(self.folder) if r['type'] == 'removed']
        self.assertEqual(len(removed), 2)

    def test_encoder_failure_is_reported_and_retried_later(self):
        rec = self.make(factory=failing_factory)
        rec.write(frame(), BASE)
        rec.write(frame(), BASE + 1)               # 还在等待期：不重试，直接丢
        self.assertEqual(rec.state, 'error')
        self.assertIn('编码器打不开', rec.error)
        self.assertEqual(rec.dropped, 2)
        rec.writer_factory = fake_factory
        rec.write(frame(), BASE + recorder.REOPEN_PAUSE_S + 0.1)
        self.assertEqual(rec.state, 'recording')
        self.assertIsNone(rec.error)
        rec.close_segment()

    def test_recover_unfinished_segment_after_power_loss(self):
        """上次没收尾：视频和逐帧时间都在、索引里没有 → 启动时补登，并标 recovered。"""
        (self.folder / 'station40_20231114-221320.mkv').write_bytes(b'x' * 300)
        (self.folder / 'station40_20231114-221320.frames.csv').write_text(
            f'frame,wall\n0,{BASE:.3f}\n1,{BASE + 0.1:.3f}\n2,{BASE + 0.2:.3f}\n3,{BASE + 0.3:.3f}\n4,17000',
            encoding='utf-8')                                    # 最后一行截断了，但仍能解析成数字
        (self.folder / recorder.INDEX).write_text('{"type": "segm', encoding='utf-8')   # 写了一半的索引行
        rec = self.make()
        segments = rec.segments()
        self.assertEqual(len(segments), 1)
        self.assertTrue(segments[0]['recovered'])
        self.assertEqual(segments[0]['frameCount'], 4)
        self.assertAlmostEqual(segments[0]['endWall'], BASE + 0.3)
        self.assertEqual(segments[0]['bytes'], 300)
        rec.write(frame(), BASE + 100)                            # 之后的新段照常进索引，不被半行拖累
        rec.close_segment()
        self.assertEqual(len(rec.segments()), 2)

    def test_thread_writes_queued_frames_before_closing(self):
        rec = self.make().start()
        for n in range(5):
            rec.offer(frame(), BASE + n * 0.1)
        rec.close()
        self.assertEqual(rec.state, 'stopped')
        self.assertEqual(rec.segments()[0]['frameCount'], 5)
        status = rec.status()
        self.assertEqual((status['segments'], status['written'], status['current']), (1, 5, None))

    def test_empty_segment_is_not_indexed(self):
        rec = self.make().start()
        rec.close()
        self.assertEqual(rec.segments(), [])

    def test_opencv_backend_writes_readable_video(self):
        """真用 OpenCV 自带编码器写 5 帧，再顺序读回 5 帧（开发机路径；Jetson 上走硬件编码）。"""
        import cv2
        rec = self.make(factory=recorder.open_writer, backend='opencv')
        for n in range(5):
            rec.write(frame(value=n * 40), BASE + n * 0.1)
        rec.close_segment()
        cap = cv2.VideoCapture(str(self.folder / rec.segments()[0]['file']))
        count = 0
        while cap.read()[0]:
            count += 1
        cap.release()
        self.assertEqual(count, 5)


class FakeCap:
    def __init__(self, frames):
        self.frames = list(frames)

    def isOpened(self):
        return True

    def read(self):
        if self.frames:
            time.sleep(0.005)
            return True, self.frames.pop(0)
        return False, None

    def release(self):
        pass


class RecordingSink:
    def __init__(self, *args):
        self.offered, self.closed = [], False

    def start(self):
        return self

    def offer(self, image, wall):
        self.offered.append(wall)

    def status(self):
        return {'state': 'recording', 'offered': len(self.offered)}

    def close(self):
        self.closed = True


class CameraAttachTest(unittest.TestCase):
    """录像器挂在实时相机源上：每帧都交给录像器（墙钟与 wall_time 一致），关源时一并收尾。"""

    def station(self, recording):
        return {'id': 'station40', 'source': {'kind': 'usb', 'device': 0}, 'runtime': {'reconnectS': 60},
                'recording': recording}

    def test_frames_flow_to_recorder_and_close_together(self):
        station = self.station(CONFIG)
        camera = video_source.UsbSource(station, opener=lambda s: (FakeCap([frame()] * 3), 'fake'))
        sink = video_source.attach_recorder(camera, station, '/unused', recorder_factory=RecordingSink)
        deadline = time.monotonic() + 2
        while camera.frames < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(camera.describe()['recording']['state'], 'recording')
        camera.close()
        self.assertTrue(sink.closed)
        self.assertTrue(all(w > 1e9 for w in sink.offered))

    def test_not_attached_when_disabled(self):
        station = self.station({'enabled': False})
        camera = video_source.UsbSource(station, opener=lambda s: (FakeCap([]), 'fake'))
        self.assertIsNone(video_source.attach_recorder(camera, station, '/unused', recorder_factory=RecordingSink))
        self.assertIsNone(camera.describe()['recording'])
        camera.close()

    def test_unwritable_folder_keeps_camera_running(self):
        def broken(*args):
            raise PermissionError('只读文件系统')
        station = self.station(CONFIG)
        camera = video_source.UsbSource(station, opener=lambda s: (FakeCap([]), 'fake'))
        with self.assertLogs('edge.capture.video_source', level='WARNING'):
            self.assertIsNone(video_source.attach_recorder(camera, station, '/unused', recorder_factory=broken))
        self.assertEqual(camera.describe()['recording']['state'], 'error')
        camera.close()


DiskUsage = namedtuple('DiskUsage', 'total used free')


class StorageGuardTest(unittest.TestCase):
    """挂载点校验与剩余空间低于 15% 停录保护。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp))

    def test_unmounted_rejects_start_without_creating_dir(self):
        """未挂载时不建目录直接抛 OSError，attach_recorder 把原因写进 recording.error 且相机继续运行。"""
        mount = self.tmp / 'nvme'
        mount.mkdir()
        folder = mount / 'SOP_videos' / 'station40'
        with self.assertLogs('edge.capture.recorder', level='WARNING') as captured:
            with self.assertRaises(OSError) as ctx:
                recorder.Recorder('station40', settings(), folder, writer_factory=fake_factory,
                                  require_mount=str(mount), is_mount=lambda p: False)
        self.assertIn('未挂载', str(ctx.exception))
        self.assertFalse((mount / 'SOP_videos').exists())
        self.assertTrue(any('未挂载' in line for line in captured.output))

        station = {'id': 'station40', 'source': {'kind': 'usb', 'device': 0}, 'runtime': {'reconnectS': 60},
                   'recording': CONFIG}
        camera = video_source.UsbSource(station, opener=lambda s: (FakeCap([]), 'fake'))
        app_settings = {'recording': {'dir': str(mount / 'SOP_videos'), 'requireMount': str(mount),
                                      'minFreePercent': 15.0}}
        with mock.patch('edge.capture.recorder.os.path.ismount', return_value=False), \
                self.assertLogs('edge.capture.video_source', level='WARNING'):
            self.assertIsNone(video_source.attach_recorder(camera, station, self.tmp, app_settings=app_settings))
        rec_status = camera.describe()['recording']
        self.assertEqual(rec_status['state'], 'error')
        self.assertIn('未挂载', rec_status['error'])
        self.assertFalse((mount / 'SOP_videos').exists())
        camera.close()

    def test_prefix_trap_outside_mount_rejected(self):
        """同前缀不同目录（如 /mnt/nvme2）不能绕过挂载点校验。"""
        mount = self.tmp / 'nvme'
        other = self.tmp / 'nvme2' / 'SOP_videos' / 'station40'
        with self.assertRaises(OSError) as ctx:
            recorder.check_storage(other, require_mount=str(mount), is_mount=lambda p: True)
        self.assertIn('不在要求的挂载点', str(ctx.exception))

    def test_low_space_blocks_recording_and_logs_once(self):
        """剩余空间低于 15% 时拒绝写段、置 error 态，连续丢帧只记一条 warning。"""
        folder = self.tmp / 'rec'
        low_usage = lambda p: DiskUsage(1000, 900, 100)   # 10.0% < 15.0%
        with self.assertLogs('edge.capture.recorder', level='WARNING') as captured:
            rec = recorder.Recorder('station40', settings(segmentS=10), folder, writer_factory=fake_factory,
                                    min_free_percent=15.0, disk_usage=low_usage)
            self.assertEqual(rec.state, 'error')
            self.assertIn('10.0% < 15.0%', rec.error)
            for n in range(15):
                rec.write(frame(), BASE + n)
        self.assertEqual(rec.segments(), [])
        self.assertEqual(rec.written, 0)
        self.assertGreater(rec.dropped, 0)
        self.assertEqual(len([line for line in captured.output if '录像异常' in line]), 1)

    def test_mid_segment_low_space_stops_and_recovers(self):
        """录像途中空间跌破 15% 会收尾当前段并停录，空间恢复后自动续录。"""
        folder = self.tmp / 'rec'
        free_bytes = [500]   # 50% -> 足够
        rec = recorder.Recorder('station40', settings(segmentS=30), folder, writer_factory=fake_factory,
                                min_free_percent=15.0, disk_usage=lambda p: DiskUsage(1000, 1000 - free_bytes[0], free_bytes[0]))
        rec.write(frame(), BASE + 1)
        rec.write(frame(), BASE + 2)
        self.assertEqual(rec.state, 'recording')
        self.assertEqual(rec.written, 2)

        free_bytes[0] = 100   # 10.0% < 15.0%
        with self.assertLogs('edge.capture.recorder', level='WARNING'):
            rec.write(frame(), BASE + 8)   # 超过 SPACE_CHECK_INTERVAL_S=5s 触发检查
        self.assertEqual(rec.state, 'error')
        self.assertIsNone(rec.current)
        self.assertEqual(len(rec.segments()), 1)

        free_bytes[0] = 300   # 30.0% >= 15.0%
        with self.assertLogs('edge.capture.recorder', level='INFO'):
            rec.write(frame(), BASE + 14)   # 超过 REOPEN_PAUSE_S=5s 恢复
        self.assertEqual(rec.state, 'recording')
        self.assertIsNone(rec.error)
        rec.close_segment()
        self.assertEqual(len(rec.segments()), 2)

    def test_quota_cleanup_runs_before_space_check(self):
        """滚动配额清理先执行，旧段释放出空间后允许继续开新段。"""
        folder = self.tmp / 'rec'
        usage = [DiskUsage(1000, 900, 100)]   # 初始 10%
        rec = recorder.Recorder('station40', settings(quotaGB=1, segmentS=10), folder,
                                writer_factory=fake_factory)
        rec.write(frame(), BASE + 1)
        rec.write(frame(), BASE + 2)
        rec.close_segment()
        self.assertEqual(len(rec.segments()), 1)   # 200 B

        rec.config = {**rec.config, 'quotaGB': 1.5e-7}   # 161 B：触发先清掉旧段（200 B），再留下一帧新段（100 B）
        rec.min_free_percent = 15.0
        rec.disk_usage = lambda p: DiskUsage(1000, 700, 300) if not rec.segments() else usage[0]
        rec.write(frame(), BASE + 12)
        self.assertEqual(rec.state, 'recording')
        rec.close_segment()
        self.assertEqual(len(rec.segments()), 1)
        self.assertTrue(rec.segments()[0]['startWall'] >= BASE + 12)



class RecordingsApiTest(unittest.TestCase):
    """录像接口：按时间挑段、下载段文件与逐帧时间、断点续传、只给索引里的文件、令牌。"""

    def setUp(self):
        import json
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        import edge.tools.config
        from edge.tools.api import edge_router
        from edge.records.cycles import CycleStore
        self.tmp = Path(tempfile.mkdtemp())
        # 本机 settings 把录像指到 NVMe；测试固定回落到临时目录，避免写真实录像区
        self.settings = mock.patch.dict(recorder.SETTINGS['recording'], {'dir': ''})
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.configs = self.tmp / 'configs'
        (self.configs / 'pushed' / 'stations').mkdir(parents=True)
        station = json.loads((edge.tools.config.CONFIG_ROOT / 'pushed' / 'stations' / 'station40.json').read_text(encoding='utf-8'))
        station['recording'] = CONFIG
        (self.configs / 'pushed' / 'stations' / 'station40.json').write_text(json.dumps(station, ensure_ascii=False),
                                                                  encoding='utf-8')
        self.store = CycleStore(self.tmp / 'stations')
        self.folder = recorder.recording_folder(station, self.store.root)
        rec = recorder.Recorder('station40', settings(segmentS=10), self.folder, writer_factory=fake_factory)
        for n in range(30):                       # 三段：BASE..+10、+10..+20、+20..+30
            rec.write(frame(), BASE + n)
        rec.close_segment()
        self.names = [s['file'] for s in rec.segments()]

        def client(token=''):
            app = FastAPI()

            @app.exception_handler(KeyError)
            async def missing(request, error):
                return JSONResponse({'error': str(error)}, status_code=404)
            app.include_router(edge_router(self.store, self.configs, recordings_token=token))
            return TestClient(app)
        self.client = client

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_list_filters_by_wall_time(self):
        api = self.client()
        listed = api.get('/api/edge/stations/station40/recordings').json()
        self.assertTrue(listed['enabled'])
        self.assertEqual([s['file'] for s in listed['segments']], self.names)
        picked = api.get('/api/edge/stations/station40/recordings', params={'start': BASE + 12, 'end': BASE + 15})
        self.assertEqual([s['file'] for s in picked.json()['segments']], self.names[1:2])

    def test_download_segment_frames_and_range(self):
        api = self.client()
        video = api.get(f'/api/edge/stations/station40/recordings/{self.names[0]}')
        self.assertEqual(video.status_code, 200)
        self.assertEqual(len(video.content), 1000)
        part = api.get(f'/api/edge/stations/station40/recordings/{self.names[0]}', headers={'Range': 'bytes=900-'})
        self.assertEqual(part.status_code, 206)
        self.assertEqual(len(part.content), 100)
        frames = api.get('/api/edge/stations/station40/recordings/' + self.names[0].replace('.mkv', '.frames.csv'))
        self.assertTrue(frames.text.startswith('frame,wall\n0,'))

    def test_only_indexed_files_are_served(self):
        api = self.client()
        (self.folder / 'other.mkv').write_bytes(b'x')
        for name in ('other.mkv', 'segments.jsonl', '..%2F..%2Fsecrets.json', 'missing.mkv'):
            with self.subTest(name=name):
                self.assertEqual(api.get(f'/api/edge/stations/station40/recordings/{name}').status_code, 404)

    def test_token_required_when_configured(self):
        api = self.client('s3cret')
        self.assertEqual(api.get('/api/edge/stations/station40/recordings').status_code, 401)
        ok = api.get('/api/edge/stations/station40/recordings', headers={'Authorization': 'Bearer s3cret'})
        self.assertEqual(ok.status_code, 200)


if __name__ == '__main__':
    unittest.main()
