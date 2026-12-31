"""在 Orin 上应用一次代码发布：预检 → 备份 → 替换 → 重启 → 健康检查，失败自动回滚。

发布包由 PC 的 edge/tools/push_update.py 从 git 的某个提交打出（附 VERSION.json：提交号与文件清单），
上传到 Orin 解到临时目录后，调用**包里这份**脚本把它应用到现场代码目录。也可以在 Orin 上手动执行：

    python <解包目录>/edge/tools/apply_update.py apply --release <解包目录> --target /home/cdjg/Desktop/orin_edge
    python /home/cdjg/Desktop/orin_edge/edge/tools/apply_update.py rollback --target /home/cdjg/Desktop/orin_edge
    python /home/cdjg/Desktop/orin_edge/edge/tools/apply_update.py status --target /home/cdjg/Desktop/orin_edge

文件分类（路径相对代码目录）：
- 本机配置 config/local/.env 与现场工位配置 config/pushed/stations/：Orin 上已有就保留本机的，不覆盖；
- 已发布配置 config/pushed/published/：只增不改，同名不同内容视为冲突，整次更新中止；
- PC 侧维护的非版本化配置（config/pushed/vocabulary.json、config/pushed/video_registry.json 等）：按发布包覆盖，本机不要改；
- 运行数据 platform_data/、models/engines/、examples/：永远不碰；
- 其余是代码：覆盖；上一次发布有、这次没有的代码文件删除（只删发布清单里出现过的，手工放的文件不动）。

重启不需要 sudo：sop-orin 服务配了 Restart=always，脚本结束服务主进程，systemd 自动用新代码拉起。
健康检查：/api/edge/version 报出新提交号，且更新前在跑的工位恢复 running。
边界：只换代码，不改 /etc 下的 systemd 单元与环境文件（单元模板变化时提示人工处理），不改判定。
Python 3.8 兼容，只用标准库。
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

VERSION_FILE = 'VERSION.json'
LOCAL = ('config/local/.env', 'config/pushed/stations/')
IMMUTABLE = ('config/pushed/published/',)
UNTOUCHED = ('platform_data/', 'models/engines/', 'examples/')
SKIP_PARTS = ('__pycache__',)
UNIT_TEMPLATE = 'sop-orin.service'
SERVICE = 'sop-orin'
LD_PRELOAD_LIB = '/usr/lib/aarch64-linux-gnu/libGLdispatch.so.0'
DEFAULT_RELEASES = Path.home() / 'orin_edge_releases'
KEEP_BACKUPS = 10
PLAN_KEYS = ('write', 'delete', 'unchanged', 'keep_local', 'conflicts', 'ignored')


class UpdateError(RuntimeError):
    """更新无法继续（发布包损坏、冲突、预检失败、健康检查失败）；消息直接给人看。"""


def now():
    """本地时区的当前时间，ISO 格式到秒。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def _matches(rel, prefixes):
    """rel 等于某个前缀（文件）或位于某个前缀目录之下。"""
    return any(rel == p or (p.endswith('/') and rel.startswith(p)) for p in prefixes)


def classify(rel):
    """按相对路径给文件分类：version / local / immutable / untouched / code。"""
    if rel == VERSION_FILE:
        return 'version'
    if _matches(rel, LOCAL):
        return 'local'
    if _matches(rel, IMMUTABLE):
        return 'immutable'
    if _matches(rel, UNTOUCHED):
        return 'untouched'
    return 'code'


def sha256(path):
    """文件内容的 sha256 十六进制串。"""
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def list_files(root):
    """root 下全部文件的相对路径（/ 分隔，排序），跳过 __pycache__ 与 .pyc。"""
    root = Path(root)
    found = []
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix == '.pyc' or any(part in SKIP_PARTS for part in path.parts):
            continue
        found.append(path.relative_to(root).as_posix())
    return sorted(found)


def hashes(root, rels):
    """对 rels 中在 root 下存在的文件算 sha256，返回 {rel: sha}；不存在的不出现在结果里。"""
    root = Path(root)
    return {rel: sha256(root / rel) for rel in rels if (root / rel).is_file()}


def read_version(root):
    """读 <root>/VERSION.json；没有时返回 None，损坏时抛 UpdateError。"""
    path = Path(root) / VERSION_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise UpdateError(f'{path} 读取失败：{exc}')


def summary(version):
    """版本信息的简短摘要（不含文件清单），None 表示没有经发布脚本部署过。"""
    if not version:
        return {'commit': None}
    return {key: version.get(key) for key in ('commit', 'subject', 'committedAt', 'deployedAt')}


def plan_update(release, target, previous):
    """规划一次更新，只看哈希，不碰文件。

    release：发布包 {rel: sha}；target：现场代码目录里相关文件的 {rel: sha}（不存在的不列）；
    previous：上次发布清单里的相对路径集合（第一次部署为空）。
    返回 {write, delete, unchanged, keep_local, conflicts, ignored}，各为排序的相对路径列表。
    VERSION.json 不进规划，由应用步骤最后单独写。
    """
    plan = {key: [] for key in PLAN_KEYS}
    for rel in sorted(release):
        kind = classify(rel)
        have = target.get(rel)
        if kind == 'version':
            continue
        if kind == 'untouched':
            plan['ignored'].append(rel)
        elif have == release[rel]:
            plan['unchanged'].append(rel)
        elif have is None:
            plan['write'].append(rel)
        elif kind == 'local':
            plan['keep_local'].append(rel)
        elif kind == 'immutable':
            plan['conflicts'].append(rel)
        else:
            plan['write'].append(rel)
    for rel in sorted(set(previous) - set(release)):
        if classify(rel) == 'code' and rel in target:
            plan['delete'].append(rel)
    return plan


def describe(plan, log=print, limit=40):
    """把规划打印成人能读的清单。"""
    titles = {'write': '写入（新增或覆盖）', 'delete': '删除（上次发布有、这次没有）',
              'keep_local': '保留本机配置（不覆盖）',
              'conflicts': '冲突：已发布版本内容不同', 'ignored': '发布包里的运行数据（忽略）'}
    log(f'未变化 {len(plan["unchanged"])} 个文件')
    for key, title in titles.items():
        if not plan[key]:
            continue
        log(f'{title}：{len(plan[key])} 个')
        for rel in plan[key][:limit]:
            log(f'  {rel}')
        if len(plan[key]) > limit:
            log(f'  ……另有 {len(plan[key]) - limit} 个')


def _copy_atomic(src, dst):
    """把 src 复制到 dst：先写同目录临时文件再 os.replace，中途断电不会留下半个文件。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + '.update-tmp')
    shutil.copy2(str(src), str(tmp))
    os.replace(str(tmp), str(dst))


def _write_json(path, data):
    """写 JSON（UTF-8、LF），先写临时文件再替换。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.update-tmp')
    with open(tmp, 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    os.replace(str(tmp), str(path))


def apply_plan(plan, release_dir, target_dir, backup_dir, version):
    """按规划替换文件，动手前先把会被覆盖或删除的文件备份到 backup_dir。

    version 是要写入 VERSION.json 的内容（含 files 清单）。备份元数据 meta.json 在改动前写好，
    中途出错也能据此回滚。返回元数据 dict。
    """
    release_dir, target_dir, backup_dir = Path(release_dir), Path(target_dir), Path(backup_dir)
    touched = plan['write'] + plan['delete'] + [VERSION_FILE]
    existing = [rel for rel in touched if (target_dir / rel).is_file()]
    meta = {'at': now(), 'state': 'applying',
            'from': summary(read_version(target_dir)), 'to': summary(version),
            'replaced': [rel for rel in existing if rel not in plan['delete']],
            'deleted': list(plan['delete']),
            'created': [rel for rel in touched if rel not in existing]}
    for rel in existing:
        _copy_atomic(target_dir / rel, backup_dir / 'files' / rel)
    _write_json(backup_dir / 'meta.json', meta)
    for rel in plan['write']:
        _copy_atomic(release_dir / rel, target_dir / rel)
    for rel in plan['delete']:
        (target_dir / rel).unlink()
    _write_json(target_dir / VERSION_FILE, version)
    return meta


def rollback_files(backup_dir, target_dir):
    """按备份把代码目录恢复到更新前：删掉新增的文件，放回被覆盖和被删除的文件。返回更新后的元数据。"""
    backup_dir, target_dir = Path(backup_dir), Path(target_dir)
    meta = json.loads((backup_dir / 'meta.json').read_text(encoding='utf-8'))
    for rel in meta['created']:
        path = target_dir / rel
        if path.is_file():
            path.unlink()
    for rel in meta['replaced'] + meta['deleted']:
        _copy_atomic(backup_dir / 'files' / rel, target_dir / rel)
    meta.update({'state': 'rolled_back', 'rolledBackAt': now()})
    _write_json(backup_dir / 'meta.json', meta)
    return meta


def mark(backup_dir, state, **fields):
    """更新备份元数据的状态。"""
    path = Path(backup_dir) / 'meta.json'
    meta = json.loads(path.read_text(encoding='utf-8'))
    meta.update(state=state, **fields)
    _write_json(path, meta)
    return meta


def backups(releases):
    """备份目录列表（新的在前），每项为 (目录, 元数据)。"""
    root = Path(releases) / 'backups'
    if not root.is_dir():
        return []
    found = []
    for folder in sorted(root.iterdir(), reverse=True):
        meta = folder / 'meta.json'
        if meta.is_file():
            found.append((folder, json.loads(meta.read_text(encoding='utf-8'))))
    return found


def prune(releases, keep=KEEP_BACKUPS):
    """只保留最近 keep 份备份，返回删掉的目录名。"""
    removed = []
    for folder, _ in backups(releases)[keep:]:
        shutil.rmtree(str(folder))
        removed.append(folder.name)
    return removed


def preflight(release_dir, target_dir, plan, python=sys.executable, log=print):
    """在解包目录里叠上本机配置跑全部单测；不过就抛 UpdateError，现场代码一个字节都没动。"""
    release_dir, target_dir = Path(release_dir), Path(target_dir)
    for rel in plan['keep_local']:
        _copy_atomic(target_dir / rel, release_dir / rel)
    env = dict(os.environ)
    if os.path.exists(LD_PRELOAD_LIB):   # 与 systemd 单元一致，否则录像相关用例在 Jetson 上加载不了硬编插件
        env['LD_PRELOAD'] = LD_PRELOAD_LIB
    log('预检：在解包目录里跑全部单测……')
    done = subprocess.run([python, '-m', 'unittest', 'discover', '-s', 'tests'], cwd=str(release_dir), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    tail = '\n'.join(done.stdout.strip().splitlines()[-15:])
    if done.returncode != 0:
        raise UpdateError(f'预检单测失败，未改动现场代码：\n{tail}')
    log(tail.splitlines()[-1] if tail else '单测通过')


# ---- 服务重启与健康检查（真机上才有意义，测试里替换成假的） ----

def service_pid(service=SERVICE):
    """systemd 服务主进程号；服务没在跑返回 0，没有 systemctl 返回 None。"""
    try:
        out = subprocess.run(['systemctl', 'show', '-p', 'MainPID', '--value', service],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    except FileNotFoundError:
        return None
    try:
        return int(out.stdout.strip() or 0)
    except ValueError:
        return 0


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def restart_service(service=SERVICE, wait_exit_s=30, log=print):
    """结束服务主进程，靠 Restart=always 让 systemd 用新代码重新拉起；返回旧进程号。

    不需要 sudo（主进程属于当前用户）。服务不在 systemd 下运行时抛 UpdateError。
    SIGTERM 后 wait_exit_s 秒还没退出就 SIGKILL。
    """
    pid = service_pid(service)
    if not pid:
        raise UpdateError(f'服务 {service} 没有在 systemd 下运行，无法自动重启（手动运行的请自行重启）')
    log(f'重启服务 {service}：结束主进程 {pid}，等待 systemd 拉起……')
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait_exit_s
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.5)
    if _alive(pid):
        log(f'进程 {pid} 在 {wait_exit_s} 秒内没有退出，强制结束')
        os.kill(pid, signal.SIGKILL)
    return pid


def get_json(url, timeout=5):
    """GET 一个 JSON 接口；连不上或非 200 抛异常。"""
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def running_stations(base):
    """当前 live.state 为 running 的工位 id；服务连不上时返回空列表。"""
    try:
        data = get_json(f'{base}/stations')
    except Exception:
        return []
    return sorted(s['id'] for s in data.get('stations', []) if (s.get('live') or {}).get('state') == 'running')


def check_health(base, commit, expect_running):
    """一次健康检查，返回 (是否健康, 说明)。

    commit 为期望的提交号；为 None 表示目标是没有版本文件的旧代码（可能连 /version 接口都没有），
    只看工位状态。expect_running 是更新前在跑、更新后也应在跑的工位 id。
    """
    if commit is not None:
        try:
            running = get_json(f'{base}/version').get('commit')
        except Exception as exc:
            return False, f'版本接口不可用：{exc.__class__.__name__}'
        if running != commit:
            return False, f'正在运行的版本是 {running}，还不是 {commit}'
    try:
        data = get_json(f'{base}/stations')
    except Exception as exc:
        return False, f'工位接口不可用：{exc.__class__.__name__}'
    states = {s['id']: (s.get('live') or {}) for s in data.get('stations', [])}
    for station in expect_running:
        live = states.get(station, {})
        if live.get('state') != 'running':
            return False, f'工位 {station} 状态 {live.get("state")}，错误：{live.get("error")}'
    return True, '健康'


def wait_healthy(check, timeout_s, interval_s=2.0, clock=time.monotonic, sleep=time.sleep):
    """反复调用 check() 直到健康或超时，返回 (是否健康, 最后一次说明)。"""
    deadline = clock() + timeout_s
    ok, reason = check()
    while not ok and clock() < deadline:
        sleep(interval_s)
        ok, reason = check()
    return ok, reason


# ---- 编排 ----

class Lock:
    """同一时间只允许一次更新或回滚（Linux 上用 flock；没有 fcntl 的平台不加锁）。"""

    def __init__(self, path):
        self.path = Path(path)
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, 'w')
        try:
            import fcntl
        except ImportError:
            return self
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise UpdateError(f'另一次更新或回滚正在进行（锁 {self.path}）')
        return self

    def __exit__(self, *exc):
        self.handle.close()


def load_release(release_dir):
    """读发布包的 VERSION.json 并核对文件清单与实际内容一致，返回 (version, {rel: sha})。"""
    version = read_version(release_dir)
    if not version or not version.get('commit') or not isinstance(version.get('files'), list):
        raise UpdateError(f'{release_dir} 不是有效的发布包：缺少 {VERSION_FILE} 或其中的 commit / files')
    actual = [rel for rel in list_files(release_dir) if rel != VERSION_FILE]
    listed = sorted(version['files'])
    missing = sorted(set(listed) - set(actual))
    if missing:
        raise UpdateError(f'发布包不完整，缺少 {len(missing)} 个文件，例如 {missing[:5]}')
    return version, hashes(release_dir, listed)


def run_apply(release_dir, target_dir, releases, dry_run=False, skip_tests=False, timeout_s=180,
              base='http://127.0.0.1:8780/api/edge', restart=None, health=None, test=None, log=print):
    """应用一次发布，返回 0 成功、1 失败（已回滚）。restart/health/test 可替换，供单测注入。

    restart()：重启服务；health(commit, expect_running) -> (ok, reason)：等到健康或超时；
    test(release_dir, target_dir, plan)：预检。缺省分别是 restart_service、wait_healthy+check_health、preflight。
    """
    release_dir, target_dir, releases = Path(release_dir), Path(target_dir), Path(releases)
    restart = restart or (lambda: restart_service(log=log))
    health = health or (lambda commit, expect: wait_healthy(lambda: check_health(base, commit, expect), timeout_s))
    test = test or (lambda r, t, p: preflight(r, t, p, log=log))

    version, release = load_release(release_dir)
    current = read_version(target_dir)
    previous = set(current.get('files', [])) if current else set()
    target = hashes(target_dir, set(release) | previous)
    plan = plan_update(release, target, previous)
    log(f'发布：{version["commit"][:12]} {version.get("subject", "")}')
    log(f'现场：{(current or {}).get("commit") or "（没有版本记录）"}')
    describe(plan, log)
    if plan['conflicts']:
        raise UpdateError('已发布配置只增不改，现场同名版本内容不同；先核对两边的 config/pushed/published，更新已中止')
    if UNIT_TEMPLATE in plan['write']:
        log(f'注意：{UNIT_TEMPLATE} 有变化，/etc/systemd/system 下的单元需要人工 sudo 更新（本脚本不改）')
    if dry_run:
        log('试运行：没有改动任何文件')
        return 0
    if not plan['write'] and not plan['delete'] and current and current.get('commit') == version['commit']:
        log('现场已是该版本，无需更新')
        return 0
    if not skip_tests:
        test(release_dir, target_dir, plan)

    expect = running_stations(base)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = releases / 'backups' / f'{stamp}-{version["commit"][:7]}'
    with Lock(releases / '.lock'):
        try:
            apply_plan(plan, release_dir, target_dir, backup, dict(version, deployedAt=now()))
            log(f'已替换 {len(plan["write"])} 个、删除 {len(plan["delete"])} 个文件；备份在 {backup}')
            restart()
            ok, reason = health(version['commit'], expect)
        except Exception as exc:
            if not (backup / 'meta.json').is_file():
                raise       # 备份阶段就失败了，现场代码还没动
            ok, reason = False, f'{exc.__class__.__name__}: {exc}'
        if ok:
            mark(backup, 'applied', checkedAt=now())
            removed = prune(releases)
            log(f'更新成功：{version["commit"][:12]} 正在运行' + (f'；清理旧备份 {len(removed)} 份' if removed else ''))
            return 0
        log(f'更新失败：{reason}；开始回滚')
        meta = rollback_files(backup, target_dir)
        old = meta['from'].get('commit')
        try:
            restart()
            ok, reason = health(old, expect)
        except Exception as exc:
            ok, reason = False, f'{exc.__class__.__name__}: {exc}'
        log(f'已回滚到 {old or "更新前的代码"}：' + ('服务恢复正常' if ok else f'服务仍不正常（{reason}），需要人工排查'))
        return 1


def run_rollback(target_dir, releases, timeout_s=180, base='http://127.0.0.1:8780/api/edge',
                 restart=None, health=None, log=print):
    """手动回滚最近一次成功的更新，返回 0 成功、1 回滚后服务不正常。"""
    restart = restart or (lambda: restart_service(log=log))
    health = health or (lambda commit, expect: wait_healthy(lambda: check_health(base, commit, expect), timeout_s))
    applied = [(folder, meta) for folder, meta in backups(releases) if meta.get('state') == 'applied']
    if not applied:
        raise UpdateError('没有可回滚的更新（没有状态为 applied 的备份）')
    folder, meta = applied[0]
    log(f'回滚 {folder.name}：{meta["to"].get("commit")} → {meta["from"].get("commit") or "更新前的代码"}')
    expect = running_stations(base)
    with Lock(Path(releases) / '.lock'):
        meta = rollback_files(folder, target_dir)
        restart()
        ok, reason = health(meta['from'].get('commit'), expect)
    log('回滚完成，服务正常' if ok else f'回滚完成，但服务不正常：{reason}')
    return 0 if ok else 1


def run_status(target_dir, releases, base='http://127.0.0.1:8780/api/edge', log=print):
    """打印现场版本、正在运行的版本、服务进程与备份列表。"""
    log(f'代码目录：{target_dir}')
    log(f'文件里的版本：{json.dumps(summary(read_version(target_dir)), ensure_ascii=False)}')
    try:
        log(f'正在运行的版本：{json.dumps(get_json(f"{base}/version"), ensure_ascii=False)}')
    except Exception as exc:
        log(f'正在运行的版本：取不到（{exc.__class__.__name__}）')
    log(f'服务主进程：{service_pid()}')
    for folder, meta in backups(releases):
        log(f'备份 {folder.name}  {meta.get("state")}  {meta["from"].get("commit")} → {meta["to"].get("commit")}')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='在 Orin 上应用、回滚或查看代码发布')
    parser.add_argument('command', choices=('apply', 'rollback', 'status'))
    parser.add_argument('--target', required=True, help='现场代码目录，例如 /home/cdjg/Desktop/orin_edge')
    parser.add_argument('--release', help='apply：发布包解开后的目录')
    parser.add_argument('--releases', default=str(DEFAULT_RELEASES), help='备份与锁所在目录')
    parser.add_argument('--port', type=int, default=8780, help='边缘服务端口（健康检查用）')
    parser.add_argument('--timeout', type=float, default=180, help='健康检查最长等待秒数')
    parser.add_argument('--dry-run', action='store_true', help='apply：只打印规划，不改文件')
    parser.add_argument('--skip-tests', action='store_true', help='apply：跳过预检单测（不建议）')
    args = parser.parse_args(argv)
    base = f'http://127.0.0.1:{args.port}/api/edge'
    try:
        if args.command == 'apply':
            if not args.release:
                parser.error('apply 需要 --release')
            return run_apply(args.release, args.target, args.releases, args.dry_run, args.skip_tests,
                             args.timeout, base)
        if args.command == 'rollback':
            return run_rollback(args.target, args.releases, args.timeout, base)
        return run_status(args.target, args.releases, base)
    except UpdateError as exc:
        print(f'失败：{exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
