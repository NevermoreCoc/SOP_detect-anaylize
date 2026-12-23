"""在 PC 上把 orin_edge 的某个 git 提交发布到 Orin（也可远程回滚、查看现场版本）。

流程：确认 orin_edge 没有未提交的改动 → `git archive HEAD` 打包并附 VERSION.json（提交号与文件清单）
→ scp 到 Orin 的发布目录 → 解到临时目录 → 调用包里的 edge/tools/apply_update.py 应用
（预检单测、备份、替换、重启、健康检查，失败自动回滚）→ 清理临时目录。
需要 PC 能免密 ssh 到 Orin（BatchMode，不会弹密码）。只用标准库，PC 上任意 Python 3.8+ 可运行：

    python edge/tools/push_update.py push --host cdjg@192.168.55.1 --dry-run   # 先看会改哪些文件
    python edge/tools/push_update.py push --host cdjg@192.168.55.1
    python edge/tools/push_update.py rollback --host cdjg@192.168.55.1
    python edge/tools/push_update.py status --host cdjg@192.168.55.1

边界：只发布已提交的代码，不改 Orin 的 /etc 配置，不推 git 远程，也不下发工艺／模型（那些走边缘接口）。
"""
import argparse
import datetime
import io
import json
import shlex
import socket
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION_FILE = 'VERSION.json'
DEFAULT_TARGET = '/home/cdjg/Desktop/orin_edge'
DEFAULT_PYTHON = '/home/cdjg/miniforge3/envs/orin_py38/bin/python'
DEFAULT_RELEASES = '/home/cdjg/orin_edge_releases'
APPLY = 'edge/tools/apply_update.py'
SSH_OPTIONS = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10']


def git(*args, cwd=ROOT):
    """执行 git 并返回去掉首尾空白的输出；失败抛 CalledProcessError。"""
    done = subprocess.run(['git', *args], cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return done.stdout.decode('utf-8').strip()


def dirty_files(root=ROOT):
    """orin_edge 目录下未提交的改动（含未跟踪文件），每行一个 porcelain 记录。"""
    out = git('status', '--porcelain', '--', '.', cwd=root)
    return [line for line in out.splitlines() if line.strip()]


def version_info(root=ROOT, built_by=None):
    """当前 HEAD 的版本信息（不含文件清单）。"""
    return {'commit': git('rev-parse', 'HEAD', cwd=root),
            'subject': git('log', '-1', '--format=%s', cwd=root),
            'committedAt': git('log', '-1', '--format=%cI', cwd=root),
            'builtAt': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
            'builtBy': built_by or socket.gethostname()}


def add_version(archive, info):
    """往 git archive 产出的 tar 字节里追加 VERSION.json（info + 文件清单），返回 (新 tar 字节, 完整版本信息)。"""
    buffer = io.BytesIO(archive)
    with tarfile.open(fileobj=buffer, mode='r:') as tar:
        files = sorted(m.name for m in tar.getmembers() if m.isfile())
    if not files:
        raise ValueError('发布包为空，没有可发布的文件')
    if VERSION_FILE in files:
        raise ValueError(f'仓库里不应提交 {VERSION_FILE}（它由发布脚本生成）')
    version = dict(info, files=files)
    data = (json.dumps(version, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    buffer.seek(0)
    with tarfile.open(fileobj=buffer, mode='a:') as tar:
        member = tarfile.TarInfo(VERSION_FILE)
        member.size, member.mtime, member.mode = len(data), int(datetime.datetime.now().timestamp()), 0o644
        tar.addfile(member, io.BytesIO(data))
    return buffer.getvalue(), version


def build_package(root=ROOT):
    """把 HEAD 时的 orin_edge 子目录打成 tar（附 VERSION.json），返回 (tar 字节, 版本信息)。"""
    top = Path(git('rev-parse', '--show-toplevel', cwd=root))
    prefix = Path(root).resolve().relative_to(top.resolve()).as_posix()
    tree = 'HEAD' if prefix in ('', '.') else f'HEAD:{prefix}'
    # 必须在仓库根目录执行 git archive：在子目录下执行时 git 会把 cwd 相对路径再叠到 HEAD:<prefix> 上过滤，导致打出空包
    archive = subprocess.run(['git', 'archive', '--format=tar', tree], cwd=str(top),
                             stdout=subprocess.PIPE, check=True).stdout
    return add_version(archive, version_info(root))


def apply_command(python, staging, target, releases, extra=()):
    """拼 Orin 上执行 apply 的命令（参数都做 shell 转义）。"""
    parts = [python, f'{staging}/{APPLY}', 'apply', '--release', staging, '--target', target,
             '--releases', releases, *extra]
    return ' '.join(shlex.quote(p) for p in parts)


def remote_push_script(python, target, releases, package, extra=()):
    """Orin 上解包、应用、清理的一段 sh：应用失败也会清掉临时目录，退出码沿用 apply 的。"""
    staging = f'{releases}/staging'
    q = shlex.quote
    return '; '.join([
        f'rm -rf {q(staging)}', f'mkdir -p {q(staging)}',
        f'tar xf {q(package)} -C {q(staging)} || exit 3',
        apply_command(python, staging, target, releases, extra), 'rc=$?',
        f'rm -rf {q(staging)} {q(package)}', 'exit $rc'])


def ssh(host, command):
    """在 Orin 上执行命令，输出直接打到本机终端，返回退出码。"""
    return subprocess.run(['ssh', *SSH_OPTIONS, host, command]).returncode


def push(args):
    dirty = dirty_files()
    if dirty:
        print('orin_edge 有未提交的改动，只发布已提交的代码：', file=sys.stderr)
        for line in dirty[:20]:
            print(f'  {line}', file=sys.stderr)
        return 2
    data, version = build_package()
    name = f'orin_edge-{version["commit"][:12]}.tar'
    package = f'{args.releases}/incoming/{name}'
    print(f'打包 {version["commit"][:12]} {version["subject"]}：{len(version["files"])} 个文件，{len(data) / 1e6:.1f} MB')
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_bytes(data)
        if ssh(args.host, f'mkdir -p {shlex.quote(args.releases)}/incoming') != 0:
            print(f'连不上 {args.host}（需要免密 ssh）', file=sys.stderr)
            return 2
        done = subprocess.run(['scp', '-q', *SSH_OPTIONS, str(local), f'{args.host}:{package}'])
        if done.returncode != 0:
            print('上传失败', file=sys.stderr)
            return 2
    extra = [*(['--dry-run'] if args.dry_run else []), *(['--skip-tests'] if args.skip_tests else []),
             '--timeout', str(args.timeout)]
    return ssh(args.host, remote_push_script(args.python, args.target, args.releases, package, extra))


def on_target(args, command):
    """在 Orin 上用现场代码里的 apply_update.py 执行 rollback / status。"""
    parts = [args.python, f'{args.target}/{APPLY}', command, '--target', args.target, '--releases', args.releases]
    if command == 'rollback':
        parts += ['--timeout', str(args.timeout)]
    return ssh(args.host, ' '.join(shlex.quote(p) for p in parts))


def main(argv=None):
    parser = argparse.ArgumentParser(description='把 orin_edge 发布到 Orin、远程回滚或查看现场版本')
    parser.add_argument('command', choices=('push', 'rollback', 'status'))
    parser.add_argument('--host', required=True, help='Orin 的 ssh 地址，例如 cdjg@192.168.55.1')
    parser.add_argument('--target', default=DEFAULT_TARGET, help='Orin 上的代码目录')
    parser.add_argument('--python', default=DEFAULT_PYTHON, help='Orin 上运行服务的 Python')
    parser.add_argument('--releases', default=DEFAULT_RELEASES, help='Orin 上放发布包与备份的目录')
    parser.add_argument('--timeout', type=float, default=180, help='健康检查最长等待秒数')
    parser.add_argument('--dry-run', action='store_true', help='push：只看会改哪些文件')
    parser.add_argument('--skip-tests', action='store_true', help='push：跳过 Orin 上的预检单测（不建议）')
    args = parser.parse_args(argv)
    if args.command == 'push':
        return push(args)
    return on_target(args, args.command)


if __name__ == '__main__':
    sys.exit(main())
