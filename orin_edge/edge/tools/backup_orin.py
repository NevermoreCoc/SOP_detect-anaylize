"""在 PC 上一键备份 AGX Orin 工位端的恢复所需状态（配置、模型与引擎、环境清单、系统文件）。

通过 ssh + tar 流式拉回 PC（Windows 上没有 rsync），生成文件清单 MANIFEST.json、SHA256SUMS.txt
校验文件与 RESTORE.md 恢复说明；不备份录像文件（体积太大，PC 已有拉取机制），也不尝试抓取只有
root 能读的 NetworkManager 凭据（由 RESTORE.md 给出手工 sudo 导出命令）。
只用标准库，Python 3.8+ 兼容：

    python edge/tools/backup_orin.py --host cdjg@192.168.55.1 --dest D:\\orin_backup\\20261217 --dry-run
    python edge/tools/backup_orin.py --host cdjg@192.168.55.1 --dest D:\\orin_backup\\20261217
    python edge/tools/backup_orin.py --dest D:\\orin_backup\\20261217 --verify-only
"""
import argparse
import datetime
import hashlib
import json
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

DEFAULT_TARGET = '/home/cdjg/Desktop/orin_edge'
DEFAULT_CONDA = '/home/cdjg/miniforge3'
DEFAULT_ENV = 'orin_py38'
SSH_OPTIONS = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10']

STATE_ITEMS = ('config', 'models', 'platform_data', 'VERSION.json')
STATE_EXCLUDES = ('__pycache__', '*.pyc', '*.mkv', '*.mp4', '*.avi')
SYSTEM_PATHS = (
    '/etc/systemd/system/sop-orin.service',
    '/etc/fstab',
    '/etc/udev/rules.d',
    '/etc/hosts',
    '/etc/hostname',
    '/etc/systemd/timesyncd.conf',
)


def _now_iso():
    """本地时区的当前时间，ISO 格式到秒。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def build_state_tar_cmd(target=DEFAULT_TARGET):
    """构造打包 Orin 现场配置、模型与运行数据的远端命令（显式排除录像与缓存）。"""
    q = shlex.quote
    checks = ' '.join(f'[ -e {q(target)}/{item} ] && items="$items "{q(item)};' for item in STATE_ITEMS)
    excludes = ' '.join(f'--exclude={q(pattern)}' for pattern in STATE_EXCLUDES)
    return (f'items=""; {checks} '
            f'[ -n "$items" ] || {{ echo "未找到可备份目录：{target}" >&2; exit 2; }}; '
            f'eval "tar -czf - -C {q(target)} {excludes} $items"')


def build_system_tar_cmd():
    """构造打包 Orin 系统配置文件的远端命令（仅打包普通用户可读项，不调用 sudo）。"""
    q = shlex.quote
    checks = []
    for abs_path in SYSTEM_PATHS:
        rel = abs_path.lstrip('/')
        checks.append(f'[ -r {q(abs_path)} ] && items="$items "{q(rel)};')
    return ('items=""; ' + ' '.join(checks) + ' '
            '[ -n "$items" ] || { echo "未找到可备份的系统配置" >&2; exit 2; }; '
            'eval "tar -czf - -C / --ignore-failed-read $items"')


def manifest_commands(conda_root=DEFAULT_CONDA, env_name=DEFAULT_ENV):
    """返回 [(清单文件名, 远端命令)]，用于导出 conda/pip/dpkg/MVS 与系统档案。"""
    q = shlex.quote
    conda_bin = f'{conda_root.rstrip("/")}/bin/conda'
    pip_bin = f'{conda_root.rstrip("/")}/envs/{env_name}/bin/pip'
    sys_cmd = ' && '.join([
        'echo "=== HOSTNAME ===" && hostname',
        'echo "=== UNAME ===" && uname -a',
        'echo "=== OS_RELEASE ===" && cat /etc/os-release 2>/dev/null || true',
        'echo "=== NV_TEGRA ===" && cat /etc/nv_tegra_release 2>/dev/null || true',
        'echo "=== NVPMODEL ===" && (nvpmodel -q 2>/dev/null || true)',
        'echo "=== LSBLK ===" && lsblk -f 2>/dev/null || true',
        'echo "=== DF ===" && df -h',
        'echo "=== IP ===" && ip -br addr',
        'echo "=== TIMEDATECTL ===" && timedatectl status 2>/dev/null || true',
        'echo "=== ENABLED_UNITS ===" && systemctl list-unit-files --state=enabled --no-pager 2>/dev/null || true',
    ])
    mvs_cmd = ('head -n 20 /opt/MVS/ReleaseNote_EN.txt 2>/dev/null || true; '
               'echo "=== /opt/MVS ==="; ls -la /opt/MVS 2>/dev/null || true')
    return [
        ('conda_env_export.yml', f'{q(conda_bin)} env export -n {q(env_name)}'),
        ('conda_list.txt', f'{q(conda_bin)} list -n {q(env_name)}'),
        ('pip_freeze.txt', f'{q(pip_bin)} freeze'),
        ('dpkg_list.txt', 'dpkg -l'),
        ('mvs_version.txt', mvs_cmd),
        ('system_info.txt', sys_cmd),
    ]


def sha256_file(path):
    """流式计算文件 SHA-256 十六进制摘要。"""
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify_tar_gz(path):
    """校验 tar.gz 压缩包可读且非空，损坏或空包时抛 RuntimeError。"""
    path = Path(path)
    try:
        with tarfile.open(path, 'r:gz') as tar:
            members = tar.getmembers()
    except (OSError, tarfile.TarError) as exc:
        raise RuntimeError(f'压缩包损坏或无法读取 {path}：{exc}') from exc
    if not members:
        raise RuntimeError(f'压缩包为空：{path}')
    return len(members)


def render_restore_doc(host, target, conda_root, env_name, dest):
    """生成恢复文档 RESTORE.md（含手工 sudo 导出敏感配置、重装恢复与 eMMC 整盘镜像说明）。"""
    return f"""# AGX Orin 整机备份与恢复说明

- 备份来源：`{host}`（代码目录 `{target}`，环境 `{conda_root}/envs/{env_name}`）
- 本地目录：`{dest}`
- 生成时间：{_now_iso()}

## 1. 本备份包含与不包含的内容

- **已包含**：
  - `orin_edge_state.tar.gz`：`config/`（含本机 `local/.env`、`pushed/stations/`、`pushed/vocabulary.json`、`pushed/video_registry.json` 与已发布版本）、`models/`（含 `.pt` 与 TensorRT `.engine`）、`platform_data/`、`VERSION.json`
  - `system_files.tar.gz`：`/etc/systemd/system/sop-orin.service`、`/etc/fstab`、`/etc/udev/rules.d/`、`/etc/hosts`、`/etc/hostname`、`/etc/systemd/timesyncd.conf`
  - `manifests/`：`conda_env_export.yml`、`conda_list.txt`、`pip_freeze.txt`、`dpkg_list.txt`、`mvs_version.txt`、`system_info.txt`
  - `MANIFEST.json` 与 `SHA256SUMS.txt`
- **故意不包含**：
  - 录像文件（`*.mkv`、`*.mp4`、`*.avi`，体积大且 PC 端已有增量拉取机制）；
  - 需要 `root` 权限才能读取的 `/etc/NetworkManager/system-connections/`（见第 2 节手工导出）。

## 2. 必须由人工用 sudo 补充导出的敏感配置

> [!CAUTION]
> `config/local/.env` 内含相机密码与接口访问令牌（`SOP_EDGE_TOKEN`），已随 `orin_edge_state.tar.gz` 备份；
> `/etc/NetworkManager/system-connections/` 内含产线固定 IP 与 Wi-Fi 凭据。
> **严禁提交到 git 仓库**，请保存到受限目录并妥善保管。

在 Orin 上手工执行以下命令打包敏感配置，拷回 PC 后立即删除 Orin 上的临时包：

```bash
# 1) 在 Orin 上用 sudo 打包
sudo tar -czf /tmp/orin_secrets.tar.gz \\
  /etc/NetworkManager/system-connections
sudo chown cdjg:cdjg /tmp/orin_secrets.tar.gz
chmod 600 /tmp/orin_secrets.tar.gz
```

```powershell
# 2) 在 PC 上拉回（放到备份目录外的安全位置或与本目录同级保管）
scp cdjg@192.168.55.1:/tmp/orin_secrets.tar.gz "{dest}\\orin_secrets.tar.gz"

# 3) 拉回并核对后，立刻删掉 Orin 上的临时文件
ssh cdjg@192.168.55.1 "rm -f /tmp/orin_secrets.tar.gz"
```

## 3. 重刷 JetPack 5.1.2 后的恢复步骤

1. **先校验备份完整性**：
   ```powershell
   python edge/tools/backup_orin.py --dest "{dest}" --verify-only
   ```
2. **基础系统与存储**：
   - 刷写与原机一致的 JetPack 5.1.2（L4T R35.4.1，CUDA 11.4，TensorRT 8.5.2）。
   - 参照 `manifests/system_info.txt` 中的 UUID 与 `system_files.tar.gz` 中的 `etc/fstab` 挂载 NVMe 到 `/mnt/nvme`。
3. **安装海康 MVS SDK**：
   - 参照 `manifests/mvs_version.txt` 安装对应版本的 MVS（5.1.1 Build 20261015），并恢复 `etc/udev/rules.d/` 中的相机权限规则。
4. **重建 Python 环境**：
   - 安装 Miniforge3 到 `{conda_root}`，使用 `manifests/conda_env_export.yml` 重建 `{env_name}`（若跨平台包名冲突，可用 JetPack 5.1.2 匹配的 `torch`/`torchvision` wheel + `manifests/pip_freeze.txt` 对齐）。
5. **恢复代码、配置、模型与服务**：
   - 克隆仓库或用 `push_update.py` 部署 `orin_edge` 代码到 `{target}`；
   - 解压 `orin_edge_state.tar.gz` 到 `{target}`（若硬件/TensorRT 版本变化，需重新运行 `python edge/tools/export_engines.py --station station40` 生成 `.engine`）；
   - 用 `sudo` 恢复 `/etc/systemd/system/sop-orin.service`，确认 `config/local/.env` 存在且服务账号可读（`chmod 600`），执行 `sudo systemctl daemon-reload && sudo systemctl enable --now sop-orin`。

## 4. eMMC 整盘镜像备份与恢复（仅文档步骤，需 Ubuntu 主机）

若需保留整张 64 GB eMMC 的克隆镜像（包含系统盘全部系统包与内核），**必须准备一台 x86_64 Ubuntu 主机**，并通过 USB-C 线连接 AGX Orin 的刷机口：

1. 在 Ubuntu 主机安装对应版本 NVIDIA L4T BSP（`Linux_for_Tegra`，R35.4.1）。
2. 让 Orin 断电 → 按住 `Force Recovery (REC)` 键不放 → 接通电源/按复位键进入恢复模式，Ubuntu 主机执行 `lsusb` 应看到 `NVIDIA Corp. APX`。
3. 在 `Linux_for_Tegra` 目录执行整盘备份（仅读操作，耗时约 15～30 分钟）：
   ```bash
   # 方式 A：官方备份恢复脚本（推荐，覆盖全部分区）
   sudo ./tools/backup_restore/l4t_backup_restore.sh -b jetson-agx-orin-devkit

   # 方式 B：仅克隆 APP 根分区镜像
   sudo ./flash.sh -r -k APP -G system_backup.img jetson-agx-orin-devkit mmcblk0p1
   ```
4. 后续恢复到同型号 Orin 时，同样进入 Force Recovery 模式执行：
   ```bash
   sudo ./tools/backup_restore/l4t_backup_restore.sh -r jetson-agx-orin-devkit
   ```
"""


def write_manifest_and_sums(dest, meta):
    """统计 dest 下全部文件生成 MANIFEST.json 与 SHA256SUMS.txt（均使用 LF 行尾）。"""
    dest = Path(dest)
    entries = []
    for path in sorted(dest.rglob('*')):
        if not path.is_file():
            continue
        rel = path.relative_to(dest).as_posix()
        if rel in ('MANIFEST.json', 'SHA256SUMS.txt'):
            continue
        entries.append({'path': rel, 'bytes': path.stat().st_size, 'sha256': sha256_file(path)})
    manifest = dict(meta, files=entries)
    with open(dest / 'MANIFEST.json', 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write('\n')

    lines = []
    for path in sorted(dest.rglob('*')):
        if not path.is_file():
            continue
        rel = path.relative_to(dest).as_posix()
        if rel == 'SHA256SUMS.txt':
            continue
        lines.append(f'{sha256_file(path)}  {rel}')
    with open(dest / 'SHA256SUMS.txt', 'w', encoding='utf-8', newline='\n') as handle:
        handle.write('\n'.join(lines) + '\n')
    return manifest


def verify_backup(dest):
    """按 SHA256SUMS.txt 逐个校验备份文件，返回 (是否全部通过, 校验文件数, 错误列表)。"""
    dest = Path(dest)
    sums_path = dest / 'SHA256SUMS.txt'
    if not sums_path.is_file():
        return False, 0, [f'缺少校验文件：{sums_path}']
    errors = []
    checked = 0
    for idx, line in enumerate(sums_path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split('  ', 1)
        if len(parts) != 2:
            errors.append(f'第 {idx} 行格式错误：{line}')
            continue
        expected, rel = parts
        target = dest / rel
        if not target.is_file():
            errors.append(f'缺少文件：{rel}')
            continue
        checked += 1
        actual = sha256_file(target)
        if actual != expected:
            errors.append(f'哈希不匹配：{rel}（期望 {expected[:12]}，实际 {actual[:12]}）')
    if checked == 0 and not errors:
        errors.append('SHA256SUMS.txt 为空')
    return not errors, checked, errors


def _default_runner(host):
    """构造通过 ssh BatchMode 执行远端命令的运行器。"""
    def run(cmd, output_path=None):
        if output_path is not None:
            with open(output_path, 'wb') as out:
                done = subprocess.run(['ssh', *SSH_OPTIONS, host, cmd], stdout=out, stderr=subprocess.PIPE)
            if done.returncode != 0:
                err = done.stderr.decode('utf-8', errors='replace').strip()
                raise RuntimeError(f'远端命令失败（退出码 {done.returncode}）：{err or cmd}')
            return None
        done = subprocess.run(['ssh', *SSH_OPTIONS, host, cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode != 0:
            err = done.stderr.decode('utf-8', errors='replace').strip()
            raise RuntimeError(f'远端命令失败（退出码 {done.returncode}）：{err or cmd}')
        return done.stdout
    return run


def run_backup(host, dest, target=DEFAULT_TARGET, conda_root=DEFAULT_CONDA, env_name=DEFAULT_ENV,
               dry_run=False, runner=None, log=print):
    """执行整机备份到 dest，生成清单与校验和并现场自检；dry_run 只打印计划不写文件。"""
    dest = Path(dest)
    cmds = manifest_commands(conda_root, env_name)
    if dry_run:
        log(f'试运行：目标主机 {host}，备份目录 {dest}')
        log('将流式拉取压缩包（不备份录像）：')
        log(f'  orin_edge_state.tar.gz  <- {target}/{{config,models,platform_data,VERSION.json}}')
        log('  system_files.tar.gz     <- /etc/{systemd/system/sop-orin.service,fstab,udev/rules.d,...}')
        log('将导出清单到 manifests/：')
        for name, _ in cmds:
            log(f'  manifests/{name}')
        log('将生成 RESTORE.md、MANIFEST.json 与 SHA256SUMS.txt，并执行校验')
        return 0

    run = runner or _default_runner(host)
    manifests_dir = dest / 'manifests'
    manifests_dir.mkdir(parents=True, exist_ok=True)

    state_tar = dest / 'orin_edge_state.tar.gz'
    log(f'拉取 Orin 状态包 -> {state_tar}')
    run(build_state_tar_cmd(target), output_path=state_tar)
    state_count = verify_tar_gz(state_tar)
    log(f'  校验通过：{state_count} 个条目，{state_tar.stat().st_size / 1e6:.2f} MB')

    sys_tar = dest / 'system_files.tar.gz'
    log(f'拉取系统配置包 -> {sys_tar}')
    run(build_system_tar_cmd(), output_path=sys_tar)
    sys_count = verify_tar_gz(sys_tar)
    log(f'  校验通过：{sys_count} 个条目，{sys_tar.stat().st_size / 1e6:.2f} MB')

    for name, cmd in cmds:
        log(f'导出清单 -> manifests/{name}')
        raw = run(cmd)
        text = raw.decode('utf-8', errors='replace').replace('\r\n', '\n')
        if not text.strip():
            raise RuntimeError(f'导出 manifests/{name} 为空')
        with open(manifests_dir / name, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(text if text.endswith('\n') else text + '\n')

    restore_path = dest / 'RESTORE.md'
    with open(restore_path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(render_restore_doc(host, target, conda_root, env_name, dest))

    write_manifest_and_sums(dest, {
        'schemaVersion': 'sop.orin_backup.v1',
        'host': host,
        'target': target,
        'condaRoot': conda_root,
        'condaEnv': env_name,
        'createdAt': _now_iso(),
    })
    ok, checked, errors = verify_backup(dest)
    if not ok:
        raise RuntimeError('备份自检失败：\n' + '\n'.join(errors))
    log(f'备份完成：{dest}（{checked} 个文件 SHA-256 校验全部通过）')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='从 PC 一键备份 AGX Orin 工位端所需配置、模型与环境清单')
    parser.add_argument('--host', help='Orin 的 ssh 地址，例如 cdjg@192.168.55.1')
    parser.add_argument('--dest', required=True, help='PC 端备份输出目录（放在 git 仓库外）')
    parser.add_argument('--target', default=DEFAULT_TARGET, help='Orin 上的代码目录')
    parser.add_argument('--conda', default=DEFAULT_CONDA, help='Orin 上的 Miniforge/Conda 根目录')
    parser.add_argument('--env', default=DEFAULT_ENV, help='Orin 上的 Conda 环境名')
    parser.add_argument('--dry-run', action='store_true', help='只打印将备份的项，不连 Orin、不写文件')
    parser.add_argument('--verify-only', action='store_true', help='仅校验已有备份目录的 SHA256SUMS.txt')
    args = parser.parse_args(argv)

    if args.verify_only:
        ok, checked, errors = verify_backup(args.dest)
        if ok:
            print(f'校验通过：{args.dest}（共 {checked} 个文件）')
            return 0
        for err in errors:
            print(f'校验失败：{err}', file=sys.stderr)
        return 1

    if not args.host:
        parser.error('备份需要指定 --host（仅校验请用 --verify-only）')
    try:
        return run_backup(args.host, args.dest, target=args.target, conda_root=args.conda,
                          env_name=args.env, dry_run=args.dry_run)
    except RuntimeError as exc:
        print(f'失败：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
