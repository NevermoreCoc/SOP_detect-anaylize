"""视频管理：接入类型连接信息、密码本地保存、预览会话与测试连接接口。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.station import camera_preview, cameras


class FakeFrame:
    shape = (2, 3, 3)


class FakeCapture:
    def __init__(self, opened=True, fail=False):
        self.opened, self.fail, self.released = opened, fail, False

    def isOpened(self):
        return self.opened

    def read(self):
        if self.fail:
            raise RuntimeError('相机断开')
        return True, FakeFrame()

    def release(self):
        self.released = True


def fake_opener(target, source=None):
    return FakeCapture()


def fake_encoder(frame, width=960):
    return b'jpeg-bytes'


def fake_jpeg(width=1280, height=720):
    """带 SOF0 段的最小 JPEG 字节，供解析宽高测试。"""
    sof = b'\xff\xc0\x00\x11\x08' + height.to_bytes(2, 'big') + width.to_bytes(2, 'big') + b'\x03' + b'\x00' * 9
    return b'\xff\xd8' + sof + b'\xff\xd9'


def fake_orin_fetch(video, station, after=0, timeout=2.0, width=960, token=None):
    return fake_jpeg(), int(after) + 1


def fake_orin_status(video, station, token=None, timeout=5):
    return {'source': {'state': 'streaming', 'error': None}}


class TargetTest(unittest.TestCase):
    def test_rtsp_placeholders_use_secret_and_env(self):
        source = {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@1.2.3.4:554/Streaming/Channels/101',
                  'credentials': 'HIK_S40'}
        url = camera_preview.resolve_target(source, {'username': 'admin'}, {'password': 'p@ss'})
        self.assertEqual(url, 'rtsp://admin:p%40ss@1.2.3.4:554/Streaming/Channels/101')
        env = {'HIK_S40_USER': 'oper', 'HIK_S40_PASSWORD': 'secret'}
        self.assertEqual(camera_preview.resolve_target(source, None, None, environ=env),
                         'rtsp://oper:secret@1.2.3.4:554/Streaming/Channels/101')
        with self.assertRaisesRegex(ValueError, '缺少相机密码'):
            camera_preview.resolve_target(source, None, None, environ={})
        plain = {'kind': 'rtsp', 'url': 'rtsp://1.2.3.4:554/live'}
        self.assertEqual(camera_preview.resolve_target(plain), 'rtsp://1.2.3.4:554/live')

    def test_unsupported_and_usb_targets(self):
        with self.assertRaisesRegex(ValueError, 'MVS 工业相机'):
            camera_preview.resolve_target({'kind': 'mvs'})
        with self.assertRaisesRegex(ValueError, '浏览器直接播放'):
            camera_preview.resolve_target({'kind': 'file'})
        self.assertEqual(camera_preview.resolve_target({'kind': 'usb', 'device': '0'}), 0)
        self.assertEqual(camera_preview.resolve_target({'kind': 'usb', 'device': '/dev/video0'}), '/dev/video0')
        with self.assertRaisesRegex(ValueError, '缺少设备号'):
            camera_preview.resolve_target({'kind': 'usb'})


class SessionTest(unittest.TestCase):
    def test_session_streams_frames_and_reports_status(self):
        hub = camera_preview.PreviewHub(opener=fake_opener, encoder=fake_encoder)
        try:
            sid, session = hub.start('rtsp://camera/live')
            self.assertEqual(session.snapshot(2.0), b'jpeg-bytes')
            status = hub.status(sid)
            self.assertEqual((status['state'], status['size']), ('live', (3, 2)))
            chunk = next(camera_preview.mjpeg_stream(session, timeout=1.0))
            self.assertIn(b'--frame', chunk)
            self.assertIn(b'jpeg-bytes', chunk)
            self.assertTrue(hub.stop(sid))
            self.assertNotIn(sid, hub.sessions)
            self.assertFalse(hub.stop(sid))
        finally:
            hub.close_all()

    def test_opener_failure_becomes_error_state(self):
        def broken(target, source=None):
            raise RuntimeError('连不上相机')
        hub = camera_preview.PreviewHub(opener=broken, encoder=fake_encoder)
        sid, session = hub.start('rtsp://camera/live')
        with self.assertRaisesRegex(RuntimeError, '连不上相机'):
            session.snapshot(2.0)
        self.assertEqual(hub.status(sid)['state'], 'error')
        hub.close_all()

    def test_idle_sessions_are_recycled(self):
        hub = camera_preview.PreviewHub(opener=fake_opener, encoder=fake_encoder, max_sessions=1)
        try:
            first, _ = hub.start('rtsp://one')
            second, _ = hub.start('rtsp://two')
            self.assertNotIn(first, hub.sessions)
            self.assertIn(second, hub.sessions)
        finally:
            hub.close_all()

    def test_jpeg_size_reads_sof_dimensions(self):
        self.assertEqual(camera_preview.jpeg_size(fake_jpeg(1224, 1024)), (1224, 1024))
        self.assertIsNone(camera_preview.jpeg_size(b'not-a-jpeg'))

    def test_orin_session_streams_remote_frames(self):
        hub = camera_preview.PreviewHub()
        try:
            session = camera_preview.OrinPreviewSession(
                'http://orin.local:8781', 'station40', fetcher=fake_orin_fetch,
                status_fetcher=fake_orin_status)
            sid, _ = hub.track(session)
            self.assertTrue(hub.snapshot(sid, 2.0).startswith(b'\xff\xd8'))
            status = hub.status(sid)
            self.assertEqual((status['state'], status['size']), ('live', (1280, 720)))
            self.assertTrue(hub.stop(sid))
        finally:
            hub.close_all()

    def test_orin_snapshot_waits_for_pending_frame_and_reports_camera_error(self):
        answers = [camera_preview.OrinFrameUnavailable('暂无画面'), (fake_jpeg(), 1)]
        calls = []

        def pending_fetch(video, station, after=0, timeout=2.0, width=960, token=None):
            calls.append(after)
            item = answers.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        data, number, size = camera_preview.orin_snapshot(
            'http://orin.local:8781', 'station40', timeout=3.0, fetcher=pending_fetch,
            status_fetcher=fake_orin_status)
        self.assertEqual((number, size, data[:2]), (1, (1280, 720), b'\xff\xd8'))
        self.assertEqual(calls, [0, 0])

        def failing_fetch(*args, **kwargs):
            raise camera_preview.OrinFrameUnavailable('Orin 视频服务暂无画面')

        def error_status(*args, **kwargs):
            return {'source': {'state': 'reconnecting', 'error': '找不到 MVS SDK：/opt/MVS'}}

        with self.assertRaisesRegex(RuntimeError, '找不到 MVS SDK'):
            camera_preview.orin_snapshot('http://orin.local:8781', 'station40', timeout=3.0,
                                         fetcher=failing_fetch, status_fetcher=error_status)


class CameraApiTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app import api
        from app.storage import Store
        self.tmp = Path(tempfile.mkdtemp())
        self.registry = self.tmp / 'video_registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}),
                                 encoding='utf-8')
        self.hub = camera_preview.PreviewHub(opener=fake_opener, encoder=fake_encoder)
        self.app = api.create_app(Store(self.tmp / 'platform_data'), registry=self.registry,
                                  configs=api.sop_configs.CONFIG_ROOT, start_worker=False, preview_hub=self.hub)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.hub.close_all()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_saves_connection_and_local_password_without_exposing_it(self):
        payload = {
            'name': '1号工位海康', 'note': '主码流',
            'connection': {'protocol': 'hik', 'host': '192.168.1.64', 'port': 554, 'channel': 1,
                           'stream': 'main', 'username': 'admin', 'credentials': 'HIK_S40',
                           'transport': 'tcp', 'codec': 'h264', 'decoder': 'auto', 'password': 'should-drop'},
            'source': {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101',
                       'credentials': 'HIK_S40', 'transport': 'tcp', 'codec': 'h264', 'decoder': 'auto'},
            'password': 'camera-pass',
        }
        created = self.client.post('/api/cameras', json=payload)
        self.assertEqual(created.status_code, 200, created.text)
        record = created.json()
        self.assertTrue(record['hasPassword'])
        self.assertNotIn('password', record)
        self.assertEqual(record['connection']['protocol'], 'hik')
        self.assertNotIn('password', record['connection'])
        stored = (self.tmp / 'platform_data' / 'cameras.json').read_text(encoding='utf-8')
        self.assertNotIn('camera-pass', stored)
        self.assertNotIn('should-drop', stored)
        catalog = cameras.CameraCatalog(self.tmp / 'platform_data' / 'cameras.json')
        self.assertEqual(catalog.secret(record['id']), {'password': 'camera-pass'})
        # 编辑时密码留空：保持原密码；列表仍提示已保存密码。
        updated = self.client.post('/api/cameras', json={
            'id': record['id'], 'name': '1号工位海康', 'note': '',
            'source': payload['source'], 'connection': payload['connection'],
        })
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertTrue(updated.json()['hasPassword'])
        self.assertEqual(catalog.secret(record['id']), {'password': 'camera-pass'})
        # 删除相机同时清掉本地密码。
        self.client.delete(f'/api/cameras/{record["id"]}')
        self.assertIsNone(catalog.secret(record['id']))

    def test_preview_test_status_snapshot_and_stop(self):
        created = self.client.post('/api/cameras', json={
            'name': '海康', 'connection': {'protocol': 'hik', 'username': 'admin'},
            'source': {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@1.2.3.4:554/Streaming/Channels/101',
                       'credentials': 'HIK_S40'},
            'password': 'pw'}).json()
        started = self.client.post('/api/cameras/preview', json={'cameraId': created['id']})
        self.assertEqual(started.status_code, 200, started.text)
        info = started.json()
        self.assertEqual(info['kind'], 'mjpeg')
        status = self.client.get(f'/api/cameras/preview/{info["session"]}').json()
        self.assertEqual(status['state'], 'live')
        snapshot = self.client.get(f'/api/cameras/preview/{info["session"]}/snapshot.jpg')
        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(snapshot.content, b'jpeg-bytes')
        stopped = self.client.delete(f'/api/cameras/preview/{info["session"]}')
        self.assertTrue(stopped.json()['stopped'])
        tested = self.client.post('/api/cameras/test', json={
            'source': {'kind': 'rtsp', 'url': 'rtsp://{user}:{password}@1.2.3.4:554/x', 'credentials': 'HIK_S40'},
            'connection': {'username': 'admin'}, 'password': 'pw'})
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(tested.json()['message'], '连接成功：3×2')

    def test_mvs_without_matching_station_explains_how_to_test(self):
        response = self.client.post('/api/cameras/preview', json={'source': {'kind': 'mvs'}})
        self.assertEqual(response.status_code, 400)
        self.assertIn('没有找到使用该相机源且已配置边缘端地址的工位', response.json()['error'])

    def test_file_preview_uses_registered_video(self):
        video = self.tmp / 'clip.mp4'
        video.write_bytes(b'fake-video')
        sha = 'a' * 64
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': [
            {'sha256': sha, 'path': str(video), 'source': 'station40', 'name': '演示录像'}]}), encoding='utf-8')
        response = self.client.post('/api/cameras/preview', json={'source': {'kind': 'file', 'video': sha}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {'kind': 'video', 'url': f'/api/videos/{sha}/file', 'name': '演示录像'})
        tested = self.client.post('/api/cameras/test', json={'source': {'kind': 'file', 'video': sha}})
        self.assertEqual(tested.json()['message'], '录像可播放：演示录像')
        missing = self.client.post('/api/cameras/preview', json={'source': {'kind': 'file', 'video': 'b' * 64}})
        self.assertEqual(missing.status_code, 400)
        self.assertIn('录像不存在', missing.json()['error'])


class OrinCameraApiTest(unittest.TestCase):
    """MVS / 已下发 USB 相机经使用同一相机源的 Orin 工位视频流服务测试与预览。"""

    def setUp(self):
        from fastapi.testclient import TestClient
        from app import api
        from app.storage import Store
        self.tmp = Path(tempfile.mkdtemp())
        self.configs = self.tmp / 'configs'
        (self.configs / 'stations').mkdir(parents=True)
        (self.configs / 'stations' / 'station40.json').write_text(json.dumps({
            'id': 'station40', 'name': '40工位',
            'source': {'kind': 'mvs', 'exposureAuto': 'continuous', 'gainAuto': 'continuous'},
        }, ensure_ascii=False), encoding='utf-8')
        self.registry = self.tmp / 'video_registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}),
                                 encoding='utf-8')
        self.hub = camera_preview.PreviewHub()
        self.app = api.create_app(Store(self.tmp / 'platform_data'), registry=self.registry,
                                  configs=self.configs, start_worker=False, preview_hub=self.hub,
                                  edges={'station40': 'http://orin.local:8780'})
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.hub.close_all()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_mvs_preview_and_test_use_orin_video_service(self):
        source = {'kind': 'mvs', 'exposureAuto': 'continuous', 'gainAuto': 'continuous'}
        with mock.patch.object(camera_preview, 'fetch_orin_frame', fake_orin_fetch), \
                mock.patch.object(camera_preview, 'fetch_orin_status', fake_orin_status):
            started = self.client.post('/api/cameras/preview', json={'source': source})
            self.assertEqual(started.status_code, 200, started.text)
            info = started.json()
            self.assertEqual(info['kind'], 'mjpeg')
            status = self.client.get(f'/api/cameras/preview/{info["session"]}').json()
            self.assertEqual((status['state'], status['size']), ('live', [1280, 720]))
            snapshot = self.client.get(f'/api/cameras/preview/{info["session"]}/snapshot.jpg')
            self.assertEqual(snapshot.status_code, 200)
            self.assertTrue(snapshot.content.startswith(b'\xff\xd8'))
            self.client.delete(f'/api/cameras/preview/{info["session"]}')
            tested = self.client.post('/api/cameras/test', json={'source': source})
            self.assertEqual(tested.status_code, 200, tested.text)
            self.assertEqual(tested.json()['message'], '连接成功：通过边缘端工位 station40 取流（1280×720）')

    def test_mvs_camera_error_from_orin_is_returned(self):
        source = {'kind': 'mvs', 'exposureAuto': 'continuous', 'gainAuto': 'continuous'}

        def failing(video, station, after=0, timeout=2.0, width=960, token=None):
            raise camera_preview.OrinFrameUnavailable('Orin 视频服务暂无画面')

        def status(video, station, token=None, timeout=5):
            return {'source': {'state': 'reconnecting', 'error': '找不到 MVS SDK：/opt/MVS'}}

        with mock.patch.object(camera_preview, 'fetch_orin_frame', failing), \
                mock.patch.object(camera_preview, 'fetch_orin_status', status):
            tested = self.client.post('/api/cameras/test', json={'source': source})
        self.assertEqual(tested.status_code, 400)
        self.assertIn('找不到 MVS SDK', tested.json()['error'])


if __name__ == '__main__':
    unittest.main()
