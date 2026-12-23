"""整机备份脚本（edge/tools/backup_orin.py）中不需要真机就能测的部分。

校验远端命令构造（排除录像与缓存、不调用 sudo）、恢复文档要素、SHA-256 清单生成与篡改检出、
--dry-run 不落盘，以及用合成压缩包和替身 runner 跑通整套备份流程。
"""
import importlib.util
import io
import json
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / 'edge' / 'tools'


def load_backup():
    """按路径载入 edge/tools/backup_orin.py，避免与包名冲突。"""
    spec = importlib.util.spec_from_file_location('deploy_backup_orin', DEPLOY / 'backup_orin.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


b = load_backup()


def make_targz_bytes(files):
    """在内存里构造包含指定 {路径: 文本} 的 tar.gz 字节，供替身 runner 返回。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, text in files.items():
            data = text.encode('utf-8')
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class BackupCommandTest(unittest.TestCase):
    """远端命令构造与恢复文档内容。"""

    def test_state_tar_excludes_videos_and_caches(self):
        """验证状态包包含 config/models/platform_data，且显式排除录像与 pycache。"""
        cmd = b.build_state_tar_cmd('/opt/orin_edge')
        for item in ('config', 'models', 'platform_data', 'VERSION.json'):
            self.assertIn(item, cmd)
        for pattern in ('*.mkv', '*.mp4', '*.avi', '__pycache__', '*.pyc'):
            self.assertIn(pattern, cmd)
        self.assertNotIn('sudo', cmd)

    def test_system_tar_uses_readable_paths_without_sudo(self):
        """验证系统配置包覆盖 service/fstab/udev，且不依赖 sudo。"""
        cmd = b.build_system_tar_cmd()
        self.assertIn('/etc/systemd/system/sop-orin.service', cmd)
        self.assertIn('/etc/fstab', cmd)
        self.assertIn('/etc/udev/rules.d', cmd)
        self.assertNotIn('sudo', cmd)

    def test_restore_doc_covers_secrets_and_emmc(self):
        """验证恢复说明包含敏感配置手工 sudo 导出、安全提醒与 eMMC 恢复模式文档。"""
        doc = b.render_restore_doc('cdjg@192.168.55.1', '/home/cdjg/Desktop/orin_edge',
                                   '/home/cdjg/miniforge3', 'orin_py38', 'D:\\orin_backup\\20261217')
        self.assertIn('config/local/.env', doc)
        self.assertIn('/etc/NetworkManager/system-connections', doc)
        self.assertIn('严禁提交到 git', doc)
        self.assertIn('Force Recovery', doc)
        self.assertIn('flash.sh', doc)


class BackupFlowTest(unittest.TestCase):
    """清单校验、dry-run 与替身端到端备份。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp))

    def test_manifest_and_verify_detect_tamper(self):
        """验证正常目录通过 SHA256SUMS 校验，改坏或删掉文件能被立刻检出。"""
        (self.tmp / 'manifests').mkdir()
        (self.tmp / 'a.txt').write_bytes(b'hello\n')
        (self.tmp / 'manifests' / 'b.txt').write_bytes(b'world\n')
        manifest = b.write_manifest_and_sums(self.tmp, {'host': 'cdjg@orin'})
        self.assertEqual([f['path'] for f in manifest['files']], ['a.txt', 'manifests/b.txt'])

        ok, checked, errors = b.verify_backup(self.tmp)
        self.assertTrue(ok)
        self.assertEqual(checked, 3)
        self.assertEqual(errors, [])

        (self.tmp / 'a.txt').write_bytes(b'tampered\n')
        ok, _, errors = b.verify_backup(self.tmp)
        self.assertFalse(ok)
        self.assertTrue(any('a.txt' in err for err in errors))

        (self.tmp / 'manifests' / 'b.txt').unlink()
        ok, _, errors = b.verify_backup(self.tmp)
        self.assertFalse(ok)
        self.assertTrue(any('缺少文件' in err and 'b.txt' in err for err in errors))

    def test_dry_run_touches_nothing(self):
        """验证 --dry-run 不调用 SSH，也不创建备份目录。"""
        calls = []
        dest = self.tmp / 'out'
        logs = []
        rc = b.run_backup('cdjg@192.168.55.1', dest, dry_run=True,
                          runner=lambda cmd, output_path=None: calls.append(cmd), log=logs.append)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertFalse(dest.exists())
        self.assertTrue(any('试运行' in line for line in logs))

    def test_run_backup_end_to_end_with_fake_runner(self):
        """验证合成 tar.gz 与文本清单走完备份、压缩包可读校验和 SHA-256 自检。"""
        state_bytes = make_targz_bytes({'config/settings.json': '{}\n', 'models/pt/a.txt': 'ok\n'})
        sys_bytes = make_targz_bytes({'etc/fstab': 'UUID=1 /mnt/nvme ext4 defaults,nofail 0 2\n'})

        def fake_runner(cmd, output_path=None):
            if output_path is not None:
                data = state_bytes if '/home/cdjg/Desktop/orin_edge' in cmd else sys_bytes
                Path(output_path).write_bytes(data)
                return None
            if 'env export' in cmd:
                return b'name: orin_py38\n'
            if 'conda' in cmd and 'list' in cmd:
                return b'python 3.8.20\n'
            if 'pip' in cmd:
                return b'fastapi==0.124.4\n'
            if 'dpkg -l' in cmd:
                return b'ii  tensorrt 8.5.2.2\n'
            if '/opt/MVS' in cmd:
                return b'Version: 5.1.1 Build 20261015\n'
            return b'cdjg-desktop\n'

        dest = self.tmp / 'backup'
        rc = b.run_backup('cdjg@192.168.55.1', dest, runner=fake_runner, log=lambda *a: None)
        self.assertEqual(rc, 0)
        for rel in (
            'orin_edge_state.tar.gz',
            'system_files.tar.gz',
            'RESTORE.md',
            'MANIFEST.json',
            'SHA256SUMS.txt',
            'manifests/conda_env_export.yml',
            'manifests/conda_list.txt',
            'manifests/pip_freeze.txt',
            'manifests/dpkg_list.txt',
            'manifests/mvs_version.txt',
            'manifests/system_info.txt',
        ):
            self.assertTrue((dest / rel).is_file(), f'缺少 {rel}')
        manifest = json.loads((dest / 'MANIFEST.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['schemaVersion'], 'sop.orin_backup.v1')
        ok, checked, errors = b.verify_backup(dest)
        self.assertTrue(ok)
        self.assertEqual(errors, [])
        self.assertEqual(checked, 10)


if __name__ == '__main__':
    unittest.main()
