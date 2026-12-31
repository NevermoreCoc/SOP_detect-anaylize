"""远程更新脚本（edge/tools/apply_update.py、push_update.py）中不需要真机就能测的部分。

文件分类与规划、备份替换与回滚、冲突中止、预检失败不动现场、健康检查失败自动回滚、打包附版本文件。
全部在临时目录里用合成文件进行；重启服务与健康检查用替身函数，不连 systemd、不发 HTTP。
边界：真机上的 systemd 重启与 /api/edge/version 由部署时实测，不在这里验证。
"""
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / 'edge' / 'tools'


def load(name):
    """按文件名把 edge/tools 下的脚本当模块载入。"""
    spec = importlib.util.spec_from_file_location(f'deploy_{name}', DEPLOY / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


u = load('apply_update')


def write(root, files):
    """在 root 下写合成文件 {相对路径: 文本}，行尾 LF。"""
    for rel, text in files.items():
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))


def release(root, commit, files):
    """造一个发布包目录：合成文件 + 带文件清单的 VERSION.json。"""
    write(root, files)
    write(root, {u.VERSION_FILE: json.dumps({'commit': commit, 'subject': f'合成提交 {commit}',
                                              'files': sorted(files)})})
    return Path(root)


def read(root, rel):
    return (Path(root) / rel).read_text(encoding='utf-8')


class ClassifyTest(unittest.TestCase):
    """文件分类决定了哪些现场文件可以被覆盖。"""

    def test_categories(self):
        """验证本机配置、已发布配置、运行数据、版本文件与代码各归其类。"""
        cases = {'config/local/.env': 'local', 'config/pushed/stations/station40.json': 'local',
                 'config/pushed/published/recipes/oil-tank/v6.json': 'immutable',
                 'platform_data/stations/x.jsonl': 'untouched', 'models/engines/a/parts.engine': 'untouched',
                 'examples/input/a.mp4': 'untouched', 'VERSION.json': 'version', 'edge/tools/api.py': 'code',
                 'config/pushed/vocabulary.json': 'code', 'config/pushed/video_registry.json': 'code',
                 'models/pt/mediapipe/hand_landmarker.task': 'code', 'config/local/.env.bak': 'code'}
        for rel, kind in cases.items():
            self.assertEqual(u.classify(rel), kind, rel)


class PlanTest(unittest.TestCase):
    """规划只看哈希：覆盖代码、保留本机配置、已发布配置冲突、只删上次发布过的代码。"""

    def test_plan(self):
        """验证各类文件在内容相同、不同、缺失时分别进入哪一栏。"""
        new = {'edge/a.py': '2', 'edge/new.py': '1', 'config/local/.env': 'pc',
               'config/pushed/stations/s.json': 'pc', 'config/pushed/published/r/v1.json': 'x',
               'config/pushed/published/r/v2.json': 'y', 'tests/t.py': 'same'}
        here = {'edge/a.py': '1', 'edge/old.py': '1', 'edge/manual.py': '1', 'config/local/.env': 'orin',
                'config/pushed/published/r/v1.json': 'changed', 'tests/t.py': 'same'}
        previous = {'edge/a.py', 'edge/old.py', 'config/pushed/published/r/v0.json'}
        plan = u.plan_update(new, here, previous)
        self.assertEqual(plan['write'], ['config/pushed/published/r/v2.json', 'config/pushed/stations/s.json', 'edge/a.py',
                                         'edge/new.py'])
        self.assertEqual(plan['keep_local'], ['config/local/.env'])
        self.assertEqual(plan['conflicts'], ['config/pushed/published/r/v1.json'])
        self.assertEqual(plan['unchanged'], ['tests/t.py'])
        # edge/manual.py 不在上次发布清单里（手工放的），不删；published 永不删
        self.assertEqual(plan['delete'], ['edge/old.py'])


class ApplyTest(unittest.TestCase):
    """完整的 run_apply：重启与健康检查用替身。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp))
        self.target, self.releases = self.tmp / 'target', self.tmp / 'releases'
        write(self.target, {'edge/a.py': 'old a\n', 'edge/gone.py': 'gone\n', 'config/local/.env': 'orin\n',
                            'platform_data/stations/c.jsonl': 'records\n'})
        self.restarts, self.health_calls, self.logs = [], [], []

    def run_apply(self, rel_dir, healthy=(True,), tested=None, **kwargs):
        answers = list(healthy)

        def health(commit, expect):
            self.health_calls.append(commit)
            return (answers.pop(0) if answers else True), '替身'

        def test(r, t, p):
            if tested is not None:
                tested.append(p)
        return u.run_apply(rel_dir, self.target, self.releases, base='http://127.0.0.1:9/none',
                           restart=lambda: self.restarts.append(1), health=health, test=test,
                           log=self.logs.append, **kwargs)

    def first_release(self):
        """第一次发布：现场没有 VERSION.json，edge/gone.py 不在清单里但也不会被删。"""
        rel = release(self.tmp / 'r1', 'c1', {'edge/a.py': 'new a\n', 'edge/b.py': 'b\n',
                                             'config/local/.env': 'pc\n'})
        self.assertEqual(self.run_apply(rel), 0)
        return rel

    def test_first_release_keeps_local_and_unknown_files(self):
        """验证首次发布覆盖代码、保留本机配置和运行数据、不删清单外文件，并写入版本文件。"""
        self.first_release()
        self.assertEqual(read(self.target, 'edge/a.py'), 'new a\n')
        self.assertEqual(read(self.target, 'edge/b.py'), 'b\n')
        self.assertEqual(read(self.target, 'config/local/.env'), 'orin\n')
        self.assertTrue((self.target / 'edge/gone.py').exists())
        self.assertTrue((self.target / 'platform_data/stations/c.jsonl').exists())
        version = json.loads(read(self.target, 'VERSION.json'))
        self.assertEqual(version['commit'], 'c1')
        self.assertIn('deployedAt', version)
        self.assertEqual(self.restarts, [1])
        self.assertEqual(self.health_calls, ['c1'])
        [(folder, meta)] = u.backups(self.releases)
        self.assertEqual(meta['state'], 'applied')
        self.assertEqual(meta['from'], {'commit': None})

    def test_second_release_deletes_previous_code_and_manual_rollback(self):
        """验证第二次发布删掉上次发布过、这次没有的代码；手动回滚后恢复到第一次发布的内容。"""
        self.first_release()
        rel2 = release(self.tmp / 'r2', 'c2', {'edge/a.py': 'a v2\n', 'config/local/.env': 'pc\n'})
        self.assertEqual(self.run_apply(rel2), 0)
        self.assertFalse((self.target / 'edge/b.py').exists())
        self.assertEqual(read(self.target, 'edge/a.py'), 'a v2\n')

        rolled = u.run_rollback(self.target, self.releases, restart=lambda: self.restarts.append(1),
                                health=lambda c, e: (True, 'ok'), log=self.logs.append)
        self.assertEqual(rolled, 0)
        self.assertEqual(read(self.target, 'edge/a.py'), 'new a\n')
        self.assertEqual(read(self.target, 'edge/b.py'), 'b\n')
        self.assertEqual(json.loads(read(self.target, 'VERSION.json'))['commit'], 'c1')
        states = [meta['state'] for _, meta in u.backups(self.releases)]
        self.assertEqual(states, ['rolled_back', 'applied'])

    def test_unhealthy_rolls_back(self):
        """验证健康检查不过时自动回滚：代码与版本文件回到更新前，并再次重启、按旧提交号检查。"""
        self.first_release()
        rel2 = release(self.tmp / 'r2', 'c2', {'edge/a.py': 'broken\n', 'config/local/.env': 'pc\n'})
        self.assertEqual(self.run_apply(rel2, healthy=(False, True)), 1)
        self.assertEqual(read(self.target, 'edge/a.py'), 'new a\n')
        self.assertTrue((self.target / 'edge/b.py').exists())
        self.assertEqual(json.loads(read(self.target, 'VERSION.json'))['commit'], 'c1')
        self.assertEqual(self.health_calls, ['c1', 'c2', 'c1'])
        self.assertEqual(u.backups(self.releases)[0][1]['state'], 'rolled_back')

    def test_restart_error_rolls_back(self):
        """验证重启本身出错（例如服务不在 systemd 下）也回滚，不留半新半旧的代码。"""
        calls = []

        def restart():
            calls.append(1)
            if len(calls) == 1:
                raise u.UpdateError('服务没有在 systemd 下运行')
        rel = release(self.tmp / 'r1', 'c1', {'edge/a.py': 'new a\n'})
        code = u.run_apply(rel, self.target, self.releases, restart=restart, health=lambda c, e: (True, ''),
                           test=lambda r, t, p: None, log=self.logs.append)
        self.assertEqual(code, 1)
        self.assertEqual(read(self.target, 'edge/a.py'), 'old a\n')
        self.assertFalse((self.target / 'VERSION.json').exists())

    def test_published_conflict_aborts_untouched(self):
        """验证已发布配置同名不同内容时中止，现场文件与备份目录都没有变化。"""
        write(self.target, {'config/pushed/published/r/v1.json': 'orin version\n'})
        rel = release(self.tmp / 'r1', 'c1', {'edge/a.py': 'new a\n', 'config/pushed/published/r/v1.json': 'pc\n'})
        with self.assertRaises(u.UpdateError):
            self.run_apply(rel)
        self.assertEqual(read(self.target, 'edge/a.py'), 'old a\n')
        self.assertEqual(u.backups(self.releases), [])
        self.assertEqual(self.restarts, [])

    def test_preflight_failure_and_dry_run_touch_nothing(self):
        """验证预检失败与试运行都不改现场、不重启。"""
        rel = release(self.tmp / 'r1', 'c1', {'edge/a.py': 'new a\n'})

        def failing(r, t, p):
            raise u.UpdateError('预检单测失败')
        with self.assertRaises(u.UpdateError):
            u.run_apply(rel, self.target, self.releases, restart=lambda: self.restarts.append(1),
                        health=lambda c, e: (True, ''), test=failing, log=self.logs.append)
        self.assertEqual(self.run_apply(rel, dry_run=True), 0)
        self.assertEqual(read(self.target, 'edge/a.py'), 'old a\n')
        self.assertEqual(self.restarts, [])

    def test_same_version_is_noop(self):
        """验证现场已是该提交且没有文件要改时直接返回，不重启。"""
        rel = self.first_release()
        self.restarts.clear()
        self.assertEqual(self.run_apply(rel), 0)
        self.assertEqual(self.restarts, [])

    def test_incomplete_package_rejected(self):
        """验证清单里列了但包里没有的文件会让发布包被拒绝。"""
        rel = release(self.tmp / 'r1', 'c1', {'edge/a.py': 'x\n'})
        (rel / 'edge/a.py').unlink()
        with self.assertRaises(u.UpdateError):
            self.run_apply(rel)

    def test_preflight_overlays_local_config(self):
        """验证预检时把现场的本机配置叠进解包目录，单测用的是现场配置。"""
        rel = release(self.tmp / 'r1', 'c1', {'config/local/.env': 'pc\n', 'tests/__init__.py': ''})
        write(rel, {'tests/test_x.py': 'import unittest\n'})
        plan = u.plan_update({'config/local/.env': 'x'}, {'config/local/.env': 'y'}, set())
        u.preflight(rel, self.target, plan, log=self.logs.append)
        self.assertEqual(read(rel, 'config/local/.env'), 'orin\n')

    def test_prune_keeps_latest(self):
        """验证只保留最近 keep 份备份。"""
        for name in ('20261201-000000-a', '20261202-000000-b', '20261203-000000-c'):
            write(self.releases / 'backups' / name, {'meta.json': json.dumps({'state': 'applied', 'from': {},
                                                                                'to': {}})})
        self.assertEqual(u.prune(self.releases, keep=2), ['20261201-000000-a'])
        self.assertEqual([f.name for f, _ in u.backups(self.releases)], ['20261203-000000-c', '20261202-000000-b'])


class HealthTest(unittest.TestCase):
    """健康检查的等待逻辑（时钟与睡眠用替身）。"""

    def test_wait_until_healthy_or_timeout(self):
        """验证第三次检查健康时返回成功；一直不健康时到时间返回最后一次说明。"""
        answers = iter([(False, 'a'), (False, 'b'), (True, 'ok')])
        clock = iter(range(100))
        self.assertEqual(u.wait_healthy(lambda: next(answers), 10, clock=lambda: next(clock), sleep=lambda s: None),
                         (True, 'ok'))
        clock = iter(range(100))
        self.assertEqual(u.wait_healthy(lambda: (False, 'down'), 3, clock=lambda: next(clock), sleep=lambda s: None),
                         (False, 'down'))


class PushTest(unittest.TestCase):
    """PC 端打包：追加 VERSION.json、拼远程命令。"""

    def setUp(self):
        self.p = load('push_update')

    def tar_of(self, files):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w') as tar:
            for name, text in files.items():
                data = text.encode('utf-8')
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buffer.getvalue()

    def test_add_version_lists_files(self):
        """验证打包后多出 VERSION.json，文件清单与包内文件一致且不含它自己。"""
        data, version = self.p.add_version(self.tar_of({'edge/a.py': 'a', 'serve.py': 's'}), {'commit': 'abc'})
        self.assertEqual(version['files'], ['edge/a.py', 'serve.py'])
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = sorted(m.name for m in tar.getmembers())
            stored = json.loads(tar.extractfile('VERSION.json').read().decode('utf-8'))
        self.assertEqual(names, ['VERSION.json', 'edge/a.py', 'serve.py'])
        self.assertEqual(stored['commit'], 'abc')

    def test_version_file_must_not_be_committed(self):
        """验证仓库里误提交了 VERSION.json 时拒绝打包。"""
        with self.assertRaises(ValueError):
            self.p.add_version(self.tar_of({'VERSION.json': '{}'}), {'commit': 'abc'})

    def test_empty_archive_rejected(self):
        """验证空发布包会被拒绝，避免传上去删空或报错。"""
        with self.assertRaises(ValueError):
            self.p.add_version(self.tar_of({}), {'commit': 'abc'})

    def test_build_package_from_subdirectory(self):
        """验证子项目在仓库子目录（orin_edge/）时打包能打出全部文件且不带父目录前缀。"""
        repo = Path(tempfile.mkdtemp())

        def _force_rm(func, path, _exc):
            os.chmod(path, stat.S_IWRITE)
            func(path)

        self.addCleanup(shutil.rmtree, str(repo), False, _force_rm)
        subprocess.run(['git', 'init'], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', 'config', 'user.name', 'Test'], cwd=str(repo), check=True)
        subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=str(repo), check=True)
        write(repo, {'orin_edge/serve.py': 'print("ok")\n', 'other.txt': 'ignore\n'})
        subprocess.run(['git', 'add', '.'], cwd=str(repo), check=True)
        subprocess.run(['git', 'commit', '-m', 'init'], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)

        data, version = self.p.build_package(repo / 'orin_edge')
        self.assertEqual(version['files'], ['serve.py'])
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = sorted(m.name for m in tar.getmembers())
        self.assertEqual(names, ['VERSION.json', 'serve.py'])

    def test_remote_script_quotes_and_cleans(self):
        """验证远程脚本带上 apply 参数、对含空格的路径转义，并且无论成败都清理临时目录。"""
        script = self.p.remote_push_script('/py', '/home/x/orin edge', '/rel', '/rel/incoming/p.tar', ['--dry-run'])
        self.assertIn("'/home/x/orin edge'", script)
        self.assertIn('apply --release /rel/staging', script)
        self.assertIn('--dry-run', script)
        self.assertTrue(script.endswith('rm -rf /rel/staging /rel/incoming/p.tar; exit $rc'))


class VersionApiTest(unittest.TestCase):
    """/api/edge/version 报的是进程启动时读到的版本。"""

    def test_version_is_read_once(self):
        """验证有版本文件时去掉文件清单返回，启动后再改文件不影响接口（旧进程不会冒充新版本）。"""
        from edge.tools.api import code_version, edge_router
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp))
        self.assertEqual(code_version(tmp), {'commit': None})
        write(tmp, {'VERSION.json': json.dumps({'commit': 'c1', 'files': ['a']})})
        app = FastAPI()
        app.include_router(edge_router(cycle_store=None, code_root=tmp))
        write(tmp, {'VERSION.json': json.dumps({'commit': 'c2', 'files': ['a']})})
        self.assertEqual(TestClient(app).get('/api/edge/version').json(), {'commit': 'c1'})
        write(tmp, {'VERSION.json': '{broken'})
        self.assertIn('error', code_version(tmp))


if __name__ == '__main__':
    unittest.main()
