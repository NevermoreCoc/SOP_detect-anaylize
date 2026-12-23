"""上报：轮记录与关键帧先发、再发闭合事件；状态心跳不被事件失败拖住。

上报目标是看板地址，测试里用假的 poster 函数顶替网络请求；轮记录与 JPEG 都是合成的测试数据。
边界：只验证 Orin 侧的发法、顺序与容错，看板如何入库与统计不在本仓库。
"""
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import edge.tools.config
from edge.runtime.events import EventHub
from edge.main import create_edge_app
from edge.reporting.uplink import StationUplink
STATION = 'station40'
JPEG = b'\xff\xd8test-jpeg\xff\xd9'


def cycle_record():
    """一条最小可用的合成轮记录，用来观察上报顺序。"""
    return {
        'schemaVersion': 'sop.cycle.v1', 'id': 'station40-20261211-120000-ab12', 'station': STATION,
        'source': 'live', 'startedAt': '2026-12-11T12:00:00+08:00', 'kernelStatus': 'PASS', 'result': 'ok',
        'keyframes': {'install-seal': {'file': 'install-seal.jpg', 't': 1.0}},
    }


class UplinkTests(unittest.TestCase):
    """StationUplink 的上报顺序、失败隔离，以及事件总线向上报 sink 的转发。"""

    def test_cycle_record_and_keyframes_precede_closed_event(self):
        """验证顺序是先轮记录、再关键帧、最后事件，关键帧地址按文件名拼出。"""
        with tempfile.TemporaryDirectory() as tmp:
            record = cycle_record()
            folder = Path(tmp) / 'keyframes'
            folder.mkdir()
            (folder / 'install-seal.jpg').write_bytes(JPEG)

            class Store:
                def find(self, station_id, cycle_id):
                    return record

                def keyframe_dir(self, station_id, cycle_id):
                    return folder

            calls = []

            def poster(url, **kwargs):
                calls.append(url)
                return {'accepted': True}

            uplink = StationUplink(STATION, 'http://board:8766', Store(), lambda: {'state': 'running'}, poster=poster)
            uplink.send_cycle({'type': 'cycle_closed', 'id': record['id']})
            self.assertTrue(calls[0].endswith(f'/cycles/{record["id"]}'))
            self.assertTrue(calls[1].endswith(f'/cycles/{record["id"]}/keyframes/install-seal.jpg'))
            self.assertTrue(calls[2].endswith('/events'))

    def test_failed_event_does_not_block_status_heartbeat(self):
        """验证事件接口一直抛错时状态心跳照常继续（等到第二次状态上报即通过）。"""
        statuses, twice = [], threading.Event()

        def poster(url, **kwargs):
            if url.endswith('/status'):
                statuses.append(url)
                if len(statuses) >= 2:
                    twice.set()
                return {'accepted': True}
            raise ValueError('事件接口暂不可用')

        uplink = StationUplink(STATION, 'http://board:8766', None, lambda: {'state': 'running'}, poster=poster)
        uplink.on_event({'type': 'issue', 'message': '测试事件'})
        uplink.start()
        try:
            self.assertTrue(twice.wait(4), '事件持续失败时状态心跳仍应继续')
        finally:
            uplink.close()

    def test_status_reply_carries_display_rotation_to_runtime(self):
        """验证看板在状态心跳响应里带回的显示偏好会转给运行时，非法角度忽略。"""
        seen = []
        uplink = StationUplink(STATION, 'http://board:8766', None, lambda: {'state': 'running'},
                               poster=lambda url, **kwargs: {'display': {'rotation': 180}},
                               on_board_reply=seen.append)
        uplink._apply_status_reply(uplink.send_status())
        self.assertEqual(seen, [180])
        uplink._apply_status_reply({'display': {'rotation': 45}})
        uplink._apply_status_reply({'display': 'bogus'})
        uplink._apply_status_reply(None)
        self.assertEqual(seen, [180])

    def test_event_hub_forwards_to_uplink_sink(self):
        """验证同一个 sink 注册两次也只转发一次，事件与 JPEG 都能送到。"""
        class Sink:
            def __init__(self):
                self.events, self.frames = [], []

            def on_event(self, event):
                self.events.append(event)

            def on_jpeg(self, data):
                self.frames.append(data)

        hub, sink = EventHub(), Sink()
        hub.add_sink(sink)
        hub.add_sink(sink)
        hub.publish({'type': 'state', 'state': 'running'})
        hub.put_jpeg(JPEG)
        self.assertEqual(len(sink.events), 1)
        self.assertEqual(sink.frames, [JPEG])


class EdgeServiceTests(unittest.TestCase):
    """边缘服务的装配：启动时挂上看板上报并 start，关闭时 close 并把运行时全部停掉。"""

    def test_service_attaches_and_closes_board_uplink(self):
        """验证应用启动会给工位挂上报、退出时关闭上报并停止运行时（上报与运行时都是假的）。"""
        class Live:
            def __init__(self):
                self.hubs = {}
                self.stopped = False

            def hub(self, station_id):
                return self.hubs.setdefault(station_id, EventHub())

            def status(self, station_id):
                return {'state': 'stopped'}

            def restore(self, autostart=()):
                return []

            def stop_all(self):
                self.stopped = True

        class Uplink:
            def __init__(self):
                self.attached, self.started, self.closed = [], False, False

            def attach(self, station_id, hub, status_provider, on_board_reply=None):
                self.attached.append(station_id)
                hub.add_sink(type('Sink', (), {'on_event': lambda self, event: None,
                                               'on_jpeg': lambda self, data: None})())

            def start(self):
                self.started = True

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            live, uplink = Live(), Uplink()
            app = create_edge_app(data=Path(tmp), configs=edge.tools.config.CONFIG_ROOT, live=live, uplink=uplink)
            with TestClient(app):
                self.assertTrue(uplink.started)
            self.assertIn(STATION, uplink.attached)
            self.assertTrue(uplink.closed)
            self.assertTrue(live.stopped)


if __name__ == '__main__':
    unittest.main()
