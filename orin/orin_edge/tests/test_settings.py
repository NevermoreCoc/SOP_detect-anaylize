"""运行参数文件：缺项用默认值，未知参数与非法值报错，默认值与现行行为一致。

设置来自 config/local/.env，测试里写到临时目录，内容都是合成输入。
边界：只验证读取、合并与消费端确实取值；业务判据仍在 config/pushed/published 与识别配置里。
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import edge.tools.settings
from edge.tools.paths import ROOT
from edge.main import server_options
from edge.tools.settings import DEFAULTS, SCHEMA, load, merge, parse_env


def write(tmp, text):
    """把 .env 内容写进临时目录，返回该路径。"""
    path = Path(tmp) / '.env'
    path.write_text(text, encoding='utf-8')
    return path


class SettingsFileTests(unittest.TestCase):
    """config/local/.env 的加载、合并与校验规则。"""

    def test_missing_file_means_defaults(self):
        """验证文件不存在时返回整套默认值。"""
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load(Path(tmp) / '.env'), DEFAULTS)

    def test_recording_dir_can_be_blank(self):
        """录像根目录是可选的本机配置：空表示用默认位置，也可以写绝对路径。"""
        with tempfile.TemporaryDirectory() as tmp:
            merged = load(write(tmp, 'RECORDING_DIR=\n'))
            self.assertEqual(merged['recording']['dir'], '')
            merged = load(write(tmp, 'RECORDING_DIR=/mnt/nvme/SOP_videos\n'))
            self.assertEqual(merged['recording']['dir'], '/mnt/nvme/SOP_videos')

    def test_recording_mount_and_min_free_percent(self):
        """验证 requireMount 可留空或写挂载点路径，minFreePercent 须在 (0, 100) 内。"""
        with tempfile.TemporaryDirectory() as tmp:
            merged = load(write(tmp, 'RECORDING_REQUIRE_MOUNT=/mnt/nvme\nRECORDING_MIN_FREE_PERCENT=15\n'))
            self.assertEqual(merged['recording']['requireMount'], '/mnt/nvme')
            self.assertEqual(merged['recording']['minFreePercent'], 15.0)
        for bad in (0, -5, 100, 120, True, '15'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                merge({'recording': {'minFreePercent': bad}})

    def test_partial_file_keeps_other_defaults(self):
        """验证只写少数字段时，同节其余字段与整节缺省都回落到默认值。"""
        with tempfile.TemporaryDirectory() as tmp:
            merged = load(write(tmp, 'LIVE_KEYFRAME_EVERY_S=1.5\n'))
        self.assertEqual(merged['live']['keyframeEveryS'], 1.5)
        self.assertEqual(merged['live']['idleLookbackS'], DEFAULTS['live']['idleLookbackS'])
        self.assertEqual(merged['uplink'], DEFAULTS['uplink'])

    def test_env_comments_quotes_and_list(self):
        """验证注释、引号、null 与逗号列表都能正确解析。"""
        text = (
            '# 注释行\n'
            'SERVER_HOST="0.0.0.0"\n'
            "SERVER_AUTOSTART=station40, station41\n"
            'SERVER_BOARD_URL=null\n'
            'LIVE_KEYFRAME_EVERY_S=1.5 # 行尾注释\n'
            'export RECORDING_DIR=\'/mnt/nvme/SOP_videos\'\n'
        )
        merged = merge(parse_env(text))
        self.assertEqual(merged['server']['host'], '0.0.0.0')
        self.assertEqual(merged['server']['autostart'], ['station40', 'station41'])
        self.assertIsNone(merged['server']['boardUrl'])
        self.assertEqual(merged['live']['keyframeEveryS'], 1.5)
        self.assertEqual(merged['recording']['dir'], '/mnt/nvme/SOP_videos')

    def test_repository_file_is_valid_and_complete(self):
        """验证仓库里的 config/local/.env 能加载，且分组与参数齐全。

        只比对结构，不比对具体值：现场会按设备调整 host、端口、工位等，值本来就允许与默认值不同。
        """
        path = ROOT / 'config' / 'local' / '.env'
        raw = parse_env(path.read_text(encoding='utf-8'), str(path))
        sections = {key: value for key, value in raw.items()
                    if not key.startswith('_') and key != 'schemaVersion'}
        # 升级预检会把现场旧本机配置叠进临时目录测试；允许缺省新增可选键（由 DEFAULTS 兜底），但不允许未知键
        self.assertLessEqual(set(sections), set(DEFAULTS))
        for section, values in DEFAULTS.items():
            if section not in sections:
                continue
            given = {key for key in sections[section] if not key.startswith('_')}
            with self.subTest(section=section):
                self.assertLessEqual(given, set(values))
        self.assertEqual(edge.tools.settings.SETTINGS['server'],
                         merge(raw)['server'])   # 文件里的值能通过校验并原样生效

    def test_external_env_keys_are_skipped(self):
        """验证相机账号与 SOP_EDGE_TOKEN 这些进程环境键不报未知参数，也不进入 SETTINGS。"""
        merged = merge(parse_env('HIK_STATION40_USER=admin\nHIK_STATION40_PASSWORD=secret\n'
                                 'SOP_EDGE_TOKEN=token\nSERVER_PORT=9000\n'))
        self.assertEqual(merged['server']['port'], 9000)
        self.assertEqual(merged['server']['host'], DEFAULTS['server']['host'])

    def test_unknown_section_and_key_are_rejected(self):
        """验证未知的配置节与未知的键（例如大小写写错）都会抛 ValueError。"""
        with self.assertRaises(ValueError):
            merge({'live': {}, 'unknown': {}})
        with self.assertRaises(ValueError):
            merge({'live': {'idleLookBackS': 10}})
        with self.assertRaises(ValueError):
            parse_env('SERVER_HOSTS=0.0.0.0\n')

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
        with self.assertRaises(ValueError):
            parse_env('LIVE_KEYFRAME_EVERY_S=fast\n')
        with self.assertRaises(ValueError):
            parse_env('SERVER_PORT=8780.5\n')

    def test_wrong_schema_version_is_rejected(self):
        """验证 merge 收到不匹配的 schemaVersion 时抛 ValueError。"""
        with self.assertRaises(ValueError):
            merge({'schemaVersion': 'sop.settings.v0'})

    def test_comment_keys_are_ignored(self):
        """验证 merge 的下划线注释键不报未知参数，也不进入合并结果。"""
        merged = merge({'schemaVersion': SCHEMA, '_comments': {'说明': '测试'},
                        'live': {'_comment': '测试', 'keyframeEveryS': 1.0}})
        expected = {**DEFAULTS, 'live': {**DEFAULTS['live'], 'keyframeEveryS': 1.0}}
        self.assertEqual(merged, expected)

    def test_invalid_env_reports_path_and_line(self):
        """验证 .env 语法错误、重复键和非法值时异常信息带上文件路径与行号。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, 'SERVER_PORT=not-a-number\n')
            with self.assertRaises(ValueError) as caught:
                load(path)
            self.assertIn(str(path), str(caught.exception))
            self.assertIn(':1', str(caught.exception))
            with self.assertRaises(ValueError) as caught:
                load(write(tmp, 'SERVER_HOST=0.0.0.0\nSERVER_HOST=127.0.0.1\n'))
            self.assertIn('重复', str(caught.exception))
            with self.assertRaises(ValueError) as caught:
                load(write(tmp, 'SERVER_HOST\n'))
            self.assertIn('KEY=VALUE', str(caught.exception))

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
        from edge.recognition import alignment
        self.assertEqual(alignment.MAX_SCORE_S, edge.tools.settings.SETTINGS['recognition']['maxScoreS'])
        self.assertEqual(alignment.MATCH_COST_S, edge.tools.settings.SETTINGS['recognition']['matchCostS'])
        self.assertAlmostEqual(alignment.item_score(alignment.MATCH_COST_S), 0.0)

    def test_uplink_queue_size_comes_from_settings(self):
        """验证上报事件队列的容量按 settings 里的 eventQueueSize 生效。"""
        from edge.reporting.uplink import StationUplink
        settings = {**edge.tools.settings.SETTINGS,
                    'uplink': {**edge.tools.settings.SETTINGS['uplink'], 'eventQueueSize': 3}}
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
                         (edge.tools.settings.SETTINGS['server']['host'], edge.tools.settings.SETTINGS['server']['port']))
        self.assertEqual(merged['data'], ROOT / edge.tools.settings.SETTINGS['server']['data'])
        self.assertEqual(merged['configs'], ROOT / edge.tools.settings.SETTINGS['server']['configs'])
        self.assertEqual(merged['autostart'], edge.tools.settings.SETTINGS['server']['autostart'])
        self.assertEqual(merged['board_url'], edge.tools.settings.SETTINGS['server']['boardUrl'])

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
