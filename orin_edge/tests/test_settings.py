"""运行参数文件：缺项用默认值，未知参数与非法值报错，默认值与现行行为一致。

设置来自 config/settings.json，测试里写到临时目录，内容都是合成输入。
边界：只验证读取、合并与消费端确实取值；业务判据仍在 config/published 与识别配置里。
"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import edge.settings
from edge.core.paths import ROOT
from edge.main import server_options
from edge.settings import DEFAULTS, SCHEMA, load, merge


def write(tmp, data):
    """把设置内容写进临时目录的 settings.json，返回该路径。"""
    path = Path(tmp) / 'settings.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


class SettingsFileTests(unittest.TestCase):
    """config/settings.json 的加载、合并与校验规则。"""

    def test_missing_file_means_defaults(self):
        """验证文件不存在时返回整套默认值。"""
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load(Path(tmp) / 'settings.json'), DEFAULTS)

    def test_recording_dir_can_be_blank(self):
        """录像根目录是可选的本机配置：空表示用默认位置，也可以写绝对路径。"""
        with tempfile.TemporaryDirectory() as tmp:
            merged = load(write(tmp, {'schemaVersion': SCHEMA, 'recording': {'dir': ''}}))
            self.assertEqual(merged['recording']['dir'], '')
            merged = load(write(tmp, {'schemaVersion': SCHEMA, 'recording': {'dir': '/mnt/nvme/SOP_videos'}}))
            self.assertEqual(merged['recording']['dir'], '/mnt/nvme/SOP_videos')

    def test_partial_file_keeps_other_defaults(self):
        """验证只写少数字段时，同节其余字段与整节缺省都回落到默认值。"""
        with tempfile.TemporaryDirectory() as tmp:
            merged = load(write(tmp, {'schemaVersion': SCHEMA, 'live': {'keyframeEveryS': 1.5}}))
        self.assertEqual(merged['live']['keyframeEveryS'], 1.5)
        self.assertEqual(merged['live']['idleLookbackS'], DEFAULTS['live']['idleLookbackS'])
        self.assertEqual(merged['uplink'], DEFAULTS['uplink'])

    def test_repository_file_is_valid_and_complete(self):
        """验证仓库里的 config/settings.json 能加载，且分组与参数齐全。

        只比对结构，不比对具体值：现场会按设备调整 host、端口、工位等，值本来就允许与默认值不同。
        """
        raw = json.loads((ROOT / 'config' / 'settings.json').read_text(encoding='utf-8'))
        sections = {key: value for key, value in raw.items()
                    if not key.startswith('_') and key != 'schemaVersion'}
        self.assertEqual(sorted(sections), sorted(DEFAULTS))
        for section, values in DEFAULTS.items():
            given = {key for key in sections[section] if not key.startswith('_')}
            with self.subTest(section=section):
                self.assertEqual(given, set(values))
        self.assertEqual(edge.settings.SETTINGS['server'],
                         merge(raw)['server'])   # 文件里的值能通过校验并原样生效

    def test_unknown_section_and_key_are_rejected(self):
        """验证未知的配置节与未知的键（例如大小写写错）都会抛 ValueError。"""
        with self.assertRaises(ValueError):
            merge({'live': {}, 'unknown': {}})
        with self.assertRaises(ValueError):
            merge({'live': {'idleLookBackS': 10}})

    def test_bad_values_are_rejected(self):
        """验证类型不对、非正数与整数字段给小数（含布尔）时抛 ValueError。"""
        with self.assertRaises(ValueError):
            merge({'live': {'keyframeEveryS': 'fast'}})
        with self.assertRaises(ValueError):
            merge({'live': {'keyframeEveryS': 0}})
        with self.assertRaises(ValueError):
            merge({'uplink': {'eventQueueSize': 1.5}})
        with self.assertRaises(ValueError):
            merge({'live': {'keyframeEveryS': True}})

    def test_wrong_schema_version_is_rejected(self):
        """验证 schemaVersion 与代码里的版本不一致时抛 ValueError。"""
        with self.assertRaises(ValueError):
            merge({'schemaVersion': 'sop.settings.v0'})

    def test_comment_keys_are_ignored(self):
        """验证下划线开头的键是注释：不报未知参数，也不进入合并结果。"""
        merged = merge({'schemaVersion': SCHEMA, '_comments': {'说明': '测试'},
                        'live': {'_comment': '测试', 'keyframeEveryS': 1.0}})
        expected = {**DEFAULTS, 'live': {**DEFAULTS['live'], 'keyframeEveryS': 1.0}}
        self.assertEqual(merged, expected)

    def test_invalid_json_reports_path(self):
        """验证 JSON 语法错误时异常信息里带上文件路径，便于定位是哪份配置坏了。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            path.write_text('{', encoding='utf-8')
            with self.assertRaises(ValueError) as caught:
                load(path)
        self.assertIn(str(path), str(caught.exception))

    def test_defaults_match_current_behaviour(self):
        """验证默认值与迁移前的代码常量逐个相等；改这些值等于改行为。"""
        # 这些值来自迁移前的代码常量；改动等于改行为，需要单独说明
        self.assertEqual(DEFAULTS['live'], {'idleLookbackS': 30.0, 'keyframeEveryS': 0.5, 'manualSpanS': 0.1})
        self.assertEqual(DEFAULTS['recognition'], {'maxScoreS': 5.0, 'matchCostS': 0.5, 'occlusionReach': 0.5})
        self.assertEqual(DEFAULTS['api']['eventTimeoutS'], 10.0)
        self.assertEqual(DEFAULTS['storage'], {'retryAttempts': 50, 'retryPauseS': 0.01})


class SettingsConsumerTests(unittest.TestCase):
    """各模块确实从 settings 取值，而不是另写一套常量。"""

    def test_alignment_constants_come_from_settings(self):
        """验证对齐用的常量取自 settings，且分数在匹配代价处算得 0。"""
        from edge.core.recognition import alignment
        self.assertEqual(alignment.MAX_SCORE_S, edge.settings.SETTINGS['recognition']['maxScoreS'])
        self.assertEqual(alignment.MATCH_COST_S, edge.settings.SETTINGS['recognition']['matchCostS'])
        self.assertAlmostEqual(alignment.item_score(alignment.MATCH_COST_S), 0.0)

    def test_uplink_queue_size_comes_from_settings(self):
        """验证上报事件队列的容量按 settings 里的 eventQueueSize 生效。"""
        from edge.reporting.uplink import StationUplink
        settings = {**edge.settings.SETTINGS,
                    'uplink': {**edge.settings.SETTINGS['uplink'], 'eventQueueSize': 3}}
        uplink = StationUplink('station40', 'http://board:8766', None, lambda: {}, settings=settings)
        self.assertEqual(uplink.events.maxsize, 3)


class ServerSectionTests(unittest.TestCase):
    """server 分组：字符串、端口、工位数组与看板地址的类型校验。"""

    def test_server_values_are_merged(self):
        """验证字符串、端口、工位数组与看板地址都能被接受并原样返回。"""
        merged = merge({'server': {'host': '0.0.0.0', 'port': 9000, 'autostart': ['station40'],
                                   'boardUrl': 'https://board.example:8766'}})
        self.assertEqual(merged['server']['host'], '0.0.0.0')
        self.assertEqual(merged['server']['port'], 9000)
        self.assertEqual(merged['server']['autostart'], ['station40'])
        self.assertEqual(merged['server']['boardUrl'], 'https://board.example:8766')

    def test_server_bad_values_are_rejected(self):
        """验证工位数组写成字符串、看板地址协议不对、host 为空、端口为 0 都报错。"""
        for bad in ({'autostart': 'station40'}, {'boardUrl': 'ftp://board'}, {'host': ''}, {'port': 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                merge({'server': bad})


class ServerOptionsTests(unittest.TestCase):
    """启动参数合成：命令行 > 环境变量 BOARD_PLATFORM_URL > 配置文件 > 默认值。"""

    def options(self, **given):
        """构造 argparse 结果：未给出的项为 None。"""
        base = {'host': None, 'port': None, 'data': None, 'configs': None, 'autostart': None, 'board_url': None}
        base.update(given)
        return SimpleNamespace(**base)

    def test_defaults_come_from_settings(self):
        """验证命令行什么都没给时，全部取自配置文件的 server 分组（值按现场配置，不写死）。"""
        merged = server_options(self.options(), env={})
        self.assertEqual((merged['host'], merged['port']),
                         (edge.settings.SETTINGS['server']['host'], edge.settings.SETTINGS['server']['port']))
        self.assertEqual(merged['data'], ROOT / edge.settings.SETTINGS['server']['data'])
        self.assertEqual(merged['configs'], ROOT / edge.settings.SETTINGS['server']['configs'])
        self.assertEqual(merged['autostart'], edge.settings.SETTINGS['server']['autostart'])
        self.assertEqual(merged['board_url'], edge.settings.SETTINGS['server']['boardUrl'])

    def test_flags_override_settings_and_env(self):
        """验证命令行给出的项优先于配置文件与环境变量。"""
        merged = server_options(self.options(host='0.0.0.0', port=9000, data=Path('/tmp/d'),
                                             autostart=['station40'], board_url='http://pc:8766'),
                                env={'BOARD_PLATFORM_URL': 'http://env:8766'})
        self.assertEqual((merged['host'], merged['port']), ('0.0.0.0', 9000))
        self.assertEqual(merged['data'], Path('/tmp/d'))
        self.assertEqual(merged['autostart'], ['station40'])
        self.assertEqual(merged['board_url'], 'http://pc:8766')

    def test_env_fills_board_url_when_flag_missing(self):
        """验证没给 --board-url 时用环境变量，配置文件里的值让位。"""
        merged = server_options(self.options(), env={'BOARD_PLATFORM_URL': 'http://board:8766'})
        self.assertEqual(merged['board_url'], 'http://board:8766')

    def test_port_out_of_range_is_rejected(self):
        """验证端口超出 1~65535 时抛 ValueError，由 main 转成参数错误提示。"""
        with self.assertRaises(ValueError):
            server_options(self.options(port=70000), env={})


if __name__ == '__main__':
    unittest.main()
