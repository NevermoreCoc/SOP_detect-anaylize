"""系统加固脚本（edge/tools/harden_system.sh）静态检查与 --dry-run 验证。

校验：LF 行尾、不包含被排除的 B12/B13 操作；在 bash 可用环境跑 bash -n 与 --dry-run。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'edge' / 'tools' / 'harden_system.sh'
FORBIDDEN = ('docker', 'bluetooth', 'ModemManager', 'whoopsie', 'kerneloops', 'gdm', 'ufw', 'iptables',
             'SOP_EDGE_TOKEN')


class HardenScriptTest(unittest.TestCase):
    """加固脚本语法、范围约束与预览输出。"""

    def test_script_uses_lf_and_excludes_b12_b13(self):
        """确认脚本使用 LF 行尾且未混入 B12（停服务/桌面）和 B13（防火墙/令牌）。"""
        raw = SCRIPT.read_bytes()
        self.assertNotIn(b'\r\n', raw)
        text = raw.decode('utf-8')
        for token in FORBIDDEN:
            self.assertNotIn(token, text)

    def test_bash_syntax_and_dry_run(self):
        """在具备 bash 的环境验证语法无误、--dry-run 预览各加固项且默认不卸 GigE。"""
        bash = shutil.which('bash')
        if not bash:
            self.skipTest('当前环境没有 bash')
        # Windows 上 Git Bash 与 WSL 路径分隔符不同，统一用相对路径在仓库根下运行
        syntax = subprocess.run([bash, '-n', 'edge/tools/harden_system.sh'], cwd=str(ROOT),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        if syntax.returncode != 0 and 'WSL' in syntax.stdout:
            self.skipTest('Windows 默认 bash 为未配置的 WSL')
        self.assertEqual(syntax.returncode, 0, syntax.stdout)

        dry = subprocess.run([bash, 'edge/tools/harden_system.sh', '--dry-run'], cwd=str(ROOT),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(dry.returncode, 0, dry.stdout)
        for expected in ('SystemMaxUse=500M', 'SystemKeepFree=4G', 'RuntimeWatchdogSec=120s',
                         'WatchdogSec=120', 'rmdir /mnt/nvme/orin_edge', '尚未指定 --ntp-server',
                         '默认跳过 GigE 驱动卸载'):
            self.assertIn(expected, dry.stdout)

        opt = subprocess.run([bash, 'edge/tools/harden_system.sh', '--dry-run',
                              '--ntp-server', '10.186.130.55', '--disable-mvs-gige'],
                             cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True)
        self.assertEqual(opt.returncode, 0, opt.stdout)
        self.assertIn('NTP=10.186.130.55', opt.stdout)
        self.assertIn('driver_self_starting.sh 0', opt.stdout)
        self.assertIn('probe_stream.py', opt.stdout)


if __name__ == '__main__':
    unittest.main()
