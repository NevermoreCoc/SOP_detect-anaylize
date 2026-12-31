"""运行时期望状态的持久化：platform_data/stations/<工位>/runtime.json 的读写。

只验证落盘与读回，不碰判定；夹具是临时 CycleStore，合成输入，不连真实服务。
"""
import json
import tempfile
import unittest
from pathlib import Path

from edge.records.cycles import CycleStore
from edge.station import runtime_state


class RuntimeStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = CycleStore(self.tmp / 'stations')

    def test_desired_is_none_when_never_written(self):
        """从没写过状态的工位读不到文件，返回 None（由调用方退回 autostart 默认）。"""
        self.assertIsNone(runtime_state.desired(self.store, 'station40'))

    def test_set_running_round_trip(self):
        """写 running 后能读回；停止时 paused 一并复位为 false。"""
        runtime_state.set_running(self.store, 'station40', True, by='看板')
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': True, 'paused': False})
        runtime_state.set_running(self.store, 'station40', False)
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': False, 'paused': False})

    def test_set_running_keeps_paused_when_starting_paused(self):
        """以 initially_paused 启动时，paused 随 running 一起落盘；停止则强制清掉暂停位。"""
        runtime_state.set_running(self.store, 'station40', True, by='restore', paused=True)
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': True, 'paused': True})
        runtime_state.set_running(self.store, 'station40', False, paused=True)
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': False, 'paused': False})

    def test_set_paused_preserves_running_intent(self):
        """set_paused 只改暂停位，不改变“该不该跑”的意图与操作人。"""
        runtime_state.set_running(self.store, 'station40', True, by='看板')
        runtime_state.set_paused(self.store, 'station40', True)
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': True, 'paused': True})
        runtime_state.set_paused(self.store, 'station40', False)
        self.assertEqual(runtime_state.desired(self.store, 'station40'),
                         {'running': True, 'paused': False})
        # 文件里 by 与 updatedAt 仍留痕
        raw = json.loads((self.store.station_dir('station40') / 'runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(raw['by'], '看板')
        self.assertIn('updatedAt', raw)

    def test_corrupt_file_treated_as_missing(self):
        """写坏的 runtime.json 不挡住服务启动——按“没配置过”处理，返回 None。"""
        path = self.store.station_dir('station40') / 'runtime.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{not valid json', encoding='utf-8')
        self.assertIsNone(runtime_state.desired(self.store, 'station40'))

    def test_invalid_station_id_rejected_by_store(self):
        """工位标识带路径分隔符时 CycleStore 会拒绝，不把状态写到别处。"""
        with self.assertRaises(ValueError):
            runtime_state.set_running(self.store, '../etc', True)


if __name__ == '__main__':
    unittest.main()
