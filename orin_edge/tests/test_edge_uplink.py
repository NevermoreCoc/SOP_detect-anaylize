"""上报：轮记录与关键帧先发、再发闭合事件；状态心跳不被事件失败拖住；实时关键帧单独一条线程。

上报目标是看板地址，测试里用假的 poster 函数顶替网络请求；轮记录与 JPEG 都是合成的测试数据。
边界：只验证 Orin 侧的发法、顺序与容错，看板如何入库与统计不在本仓库。
"""
import io
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import edge.tools.config
from edge.runtime.events import EventHub
from edge.main import create_edge_app
from edge.reporting.protocol import HttpStatusError, post
from edge.reporting.uplink import KEYFRAME_ATTEMPTS, StationUplink
from edge.tools.settings import SETTINGS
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


def wait_until(condition, timeout=5.0):
    """轮询等待后台线程做到某件事；超时返回 False，由调用处断言。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


class LiveKeyframeUplinkTests(unittest.TestCase):
    """实时关键帧线程：地址、去重、放弃、换轮，以及失败时不影响其他线程。"""

    def uplink(self, poster, store=None):
        fast = {'uplink': {**SETTINGS['uplink'], 'retryS': 0.01, 'idleWaitS': 0.02, 'heartbeatS': 0.02}}
        uplink = StationUplink(STATION, 'http://board:8766', store, lambda: {'state': 'running'}, poster=poster,
                               settings=fast)
        self.addCleanup(uplink.close)
        return uplink

    @staticmethod
    def frame(cycle='ab12-1', name='install-seal.jpg', t=12.3456):
        return {'cycle': cycle, 'file': name, 't': t, 'data': JPEG}

    def test_hub_only_forwards_to_sinks_that_accept_keyframes(self):
        """验证关键帧只转给实现了 on_keyframe 的 sink，旧 sink 不受影响。"""
        class Plain:
            def on_event(self, event):
                pass

        got = []
        hub = EventHub()
        hub.add_sink(Plain())
        hub.add_sink(type('Sink', (Plain,), {'on_keyframe': lambda self, item: got.append(item)})())
        hub.put_keyframe(self.frame())
        self.assertEqual(got, [self.frame()])

    def test_keyframe_request_matches_the_board_interface(self):
        """验证地址里的轮标识、文件名与三位小数的 t，正文是 JPEG。"""
        calls = []
        uplink = self.uplink(lambda url, **kwargs: calls.append((url, kwargs)))
        uplink.send_keyframe(self.frame(name='mark__port_A.jpg'))
        url, kwargs = calls[0]
        self.assertEqual(url, f'http://board:8766/api/edge/stations/{STATION}/live/ab12-1/keyframes/'
                              'mark__port_A.jpg?t=12.346')
        self.assertEqual((kwargs['body'], kwargs['content_type']), (JPEG, 'image/jpeg'))

    def test_waiting_list_keeps_the_latest_frame_of_each_step_in_this_cycle(self):
        """验证同一步只留最新一张；换轮或一轮结束、作废时清空。"""
        uplink = self.uplink(None)
        uplink.on_keyframe(self.frame(t=1.0))
        uplink.on_keyframe(self.frame(t=4.0))
        uplink.on_keyframe(self.frame(name='install-nuts.jpg'))
        self.assertEqual({k: v['t'] for k, v in uplink.keyframes.items()},
                         {'install-seal.jpg': 4.0, 'install-nuts.jpg': 12.3456})
        uplink.on_keyframe(self.frame(cycle='ab12-2'))
        self.assertEqual([v['cycle'] for v in uplink.keyframes.values()], ['ab12-2'])
        for kind in ('cycle_started', 'cycle_closed', 'cycle_discarded'):
            uplink.on_keyframe(self.frame())
            uplink.on_event({'type': kind, 'id': 'x'})
            self.assertEqual(uplink.keyframes, {}, kind)

    def test_failing_keyframes_do_not_hold_up_anything_else(self):
        """验证关键帧接口一直失败时心跳、事件、轮记录照常，且重试满次数后放弃。"""
        calls, record = [], {**cycle_record(), 'keyframes': {}}

        class Store:
            def find(self, station_id, cycle_id):
                return record

        def poster(url, **kwargs):
            calls.append(url)
            if '/live/' in url:
                raise ValueError('关键帧接口暂不可用')
            return {}

        def count(part):
            return sum(part in url for url in list(calls))

        uplink = self.uplink(poster, Store())
        uplink.start()
        uplink.on_keyframe(self.frame())
        self.assertTrue(wait_until(lambda: count('/live/') >= 1))
        uplink.on_event({'type': 'issue', 'message': '测试事件'})
        self.assertTrue(wait_until(lambda: count('/events') >= 1 and count('/status') >= 3))
        self.assertTrue(wait_until(lambda: not uplink.keyframes))
        time.sleep(0.1)
        self.assertEqual(count('/live/'), KEYFRAME_ATTEMPTS)
        uplink.on_event({'type': 'cycle_closed', 'id': record['id']})
        self.assertTrue(wait_until(lambda: count(f'/cycles/{record["id"]}') == 1 and count('/events') >= 2))

    def test_one_failing_step_does_not_block_the_others(self):
        """验证某一张一直失败时排到队尾重试，其他步骤的图照发。"""
        sent = []

        def poster(url, **kwargs):
            if 'install-seal' in url:
                raise ValueError('这一张被拒绝')
            if '/live/' in url:
                sent.append(url)

        uplink = self.uplink(poster)
        uplink.on_keyframe(self.frame())
        uplink.on_keyframe(self.frame(name='install-nuts.jpg'))
        uplink.start()
        self.assertTrue(wait_until(lambda: sent))
        self.assertIn('install-nuts', sent[0])

    def old_board(self, status):
        """旧看板没有这个接口时本轮只试一次、只记一条日志，下一轮再试一次。"""
        calls = []

        def poster(url, **kwargs):
            if '/live/' in url:
                calls.append(url)
                raise HttpStatusError(status, '没有这个接口')
            return {}

        uplink = self.uplink(poster)
        uplink.on_keyframe(self.frame())
        uplink.on_keyframe(self.frame(name='install-nuts.jpg'))
        with self.assertLogs('edge.reporting.uplink', 'WARNING') as logs:
            uplink.start()
            self.assertTrue(wait_until(lambda: uplink.keyframe_skip == 'ab12-1'))
            uplink.on_keyframe(self.frame(name='wet-pad.jpg'))
            time.sleep(0.1)
            self.assertEqual((len(calls), uplink.keyframes), (1, {}))
            uplink.on_keyframe(self.frame(cycle='ab12-2'))
            self.assertTrue(wait_until(lambda: uplink.keyframe_skip == 'ab12-2'))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(logs.output), 1)

    def test_old_board_without_the_interface_is_left_alone(self):
        """验证旧看板返回 404，或静态页面路由对未知 POST 返回 405 时，都不反复重试。"""
        for status in (404, 405):
            with self.subTest(status=status):
                self.old_board(status)

    def test_old_cycle_frame_is_not_requeued_after_a_new_cycle_starts(self):
        """验证旧轮的图发到一半时换轮，失败后不会放回待发列表，新轮的图照常发出。"""
        entered, release, calls = threading.Event(), threading.Event(), []

        def poster(url, **kwargs):
            if '/live/' not in url:
                return {}
            calls.append(url)
            if '/live/ab12-1/' in url:
                entered.set()
                release.wait(5)
                raise ValueError('发送失败')

        uplink = self.uplink(poster)
        uplink.on_keyframe(self.frame())
        uplink.on_keyframe(self.frame(name='install-nuts.jpg'))
        uplink.start()
        self.assertTrue(entered.wait(5))
        uplink.on_event({'type': 'cycle_started', 'cycleKey': 'ab12-2'})
        uplink.on_keyframe(self.frame(cycle='ab12-2'))
        release.set()
        self.assertTrue(wait_until(lambda: len(calls) >= 2 and not uplink.keyframes))
        time.sleep(0.1)
        self.assertEqual(['/live/ab12-1/' in url for url in calls], [True, False])

    def test_http_error_keeps_the_status_code(self):
        """验证传输层把非 2xx 报成带状态码的 ValueError，文字与原来一致。"""
        error = urllib.error.HTTPError('http://board', 404, 'Not Found', {}, io.BytesIO(b'{"error": "nope"}'))
        with mock.patch('urllib.request.urlopen', side_effect=error), self.assertRaises(ValueError) as caught:
            post('http://board:8766/x', body=JPEG)
        self.assertEqual((caught.exception.status, str(caught.exception)), (404, '边缘接口返回 404：nope'))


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
