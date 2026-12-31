#!/usr/bin/env bash
# Orin 生产环境系统加固脚本（幂等、支持 --dry-run，需 root/sudo 执行）。
#
# 包含项：
#   - B8  时间同步与 RTC 诊断（可选 --ntp-server <IP>、--prefer-rtc0）
#   - B10 systemd-journald 磁盘滚动持久化（/var/log/journal，上限 500M，保留剩余 4G）
#   - B7  systemd 系统级硬件看门狗（RuntimeWatchdogSec=120s）与 sop-orin 服务看门狗 drop-in（WatchdogSec=120）
#   - B11 海康 MVS GigE 驱动卸载与禁用（默认关闭；必须等现场接上 USB3 相机再加 --disable-mvs-gige 执行）
#   - 清理历史遗留空目录 /mnt/nvme/orin_edge（仅空目录时删除）
#
# 注意：按项目确认范围，本脚本不包含桌面/蓝牙/Docker/Wi-Fi 裁剪，也不含防火墙或令牌配置。
set -euo pipefail

DRY_RUN=0
NTP_SERVER=""
PREFER_RTC0=0
SKIP_JOURNALD=0
SKIP_HW_WATCHDOG=0
SKIP_SERVICE_WATCHDOG=0
DISABLE_MVS_GIGE=0
SKIP_CLEANUP_NVME_DIR=0

usage() {
  cat <<'EOF'
用法: sudo bash edge/tools/harden_system.sh [选项]

选项:
  --dry-run                  只打印将执行的操作与写入内容，不改动系统（无需 root）
  --ntp-server <IP>          设置厂内 NTP 时间服务器地址（不传则保留空配置并打印提醒）
  --prefer-rtc0              将 /dev/rtc 规则优先指向 rtc0（nvvrs-pseq-rtc）
  --skip-journald            跳过 journald 滚动持久化配置（默认启用：500M 上限 / 留 4G）
  --skip-hw-watchdog         跳过系统级硬件看门狗配置（默认启用：RuntimeWatchdogSec=120s）
  --skip-service-watchdog    跳过 sop-orin 看门狗 drop-in（默认启用：WatchdogSec=120）
  --disable-mvs-gige         [仅现场接上 USB3 相机后执行] 禁用并卸载海康 GigE 驱动（默认不执行）
  --skip-cleanup-nvme-dir    跳过清理空目录 /mnt/nvme/orin_edge
  -h, --help                 显示此帮助
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --ntp-server)
      [ "$#" -ge 2 ] || { echo "错误：--ntp-server 需要一个地址参数" >&2; exit 2; }
      NTP_SERVER="$2"; shift 2 ;;
    --prefer-rtc0) PREFER_RTC0=1; shift ;;
    --skip-journald) SKIP_JOURNALD=1; shift ;;
    --skip-hw-watchdog) SKIP_HW_WATCHDOG=1; shift ;;
    --skip-service-watchdog) SKIP_SERVICE_WATCHDOG=1; shift ;;
    --disable-mvs-gige) DISABLE_MVS_GIGE=1; shift ;;
    --skip-cleanup-nvme-dir) SKIP_CLEANUP_NVME_DIR=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done

log() {
  echo "[harden] $*"
}

run_cmd() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "  [dry-run] $*"
  else
    "$@"
  fi
}

write_dropin() {
  local target="$1"
  local content="$2"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "  [dry-run] 写入 $target:"
    printf '%s\n' "$content" | sed 's/^/    | /'
    return 0
  fi
  mkdir -p "$(dirname "$target")"
  printf '%s\n' "$content" > "$target"
}

if [ "$DRY_RUN" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
  echo "错误：实际应用修改需要 root 权限，请使用 sudo 执行（或加 --dry-run 预览）" >&2
  exit 1
fi

log "执行模式：$([ "$DRY_RUN" -eq 1 ] && echo 'DRY-RUN（仅预览）' || echo 'APPLY（写入系统）')"
log "步骤开关：journald=$((1 - SKIP_JOURNALD)) hw_watchdog=$((1 - SKIP_HW_WATCHDOG)) service_watchdog=$((1 - SKIP_SERVICE_WATCHDOG)) ntp=$([ -n "$NTP_SERVER" ] && echo "$NTP_SERVER" || echo '未指定(保留空)') prefer_rtc0=$PREFER_RTC0 disable_mvs_gige=$DISABLE_MVS_GIGE cleanup_nvme_dir=$((1 - SKIP_CLEANUP_NVME_DIR))"

# 1. B8: 时间同步与 RTC 诊断
log "=== [B8] 时间同步与 RTC 诊断 ==="
if [ -r /sys/class/rtc/rtc0/name ] || [ -r /sys/class/rtc/rtc1/name ]; then
  for r in /sys/class/rtc/rtc*; do
    [ -e "$r" ] || continue
    log "  $r: name=$(cat "$r/name" 2>/dev/null || echo '?') date=$(cat "$r/date" 2>/dev/null || echo '?') time=$(cat "$r/time" 2>/dev/null || echo '?')"
  done
fi
log "  说明：tegra_rtc（rtc1）掉电无电池，nvvrs-pseq-rtc（rtc0）需外接纽扣电池才能在断电后保持时钟。"
if [ "$PREFER_RTC0" -eq 1 ]; then
  write_dropin "/etc/udev/rules.d/99-sop-rtc0.rules" 'SUBSYSTEM=="rtc", KERNEL=="rtc0", SYMLINK+="rtc", OPTIONS+="link_priority=100"'
  run_cmd udevadm control --reload-rules
fi
if [ -n "$NTP_SERVER" ]; then
  write_dropin "/etc/systemd/timesyncd.conf.d/10-sop-ntp.conf" "[Time]
NTP=$NTP_SERVER"
  run_cmd timedatectl set-ntp true
  run_cmd systemctl restart systemd-timesyncd
  log "  提醒：待时间同步成功后，如已装 RTC 电池可执行 sudo hwclock --systohc -f /dev/rtc0"
else
  log "  提醒：尚未指定 --ntp-server（时间服务器地址当前留空），上线前请在确定厂内 NTP/看板地址后补跑 --ntp-server <IP>。"
fi

# 2. B10: systemd-journald 滚动持久化日志
if [ "$SKIP_JOURNALD" -eq 0 ]; then
  log "=== [B10] 配置 journald 持久化滚动日志（上限 500M，保留剩余 4G） ==="
  run_cmd mkdir -p /var/log/journal
  write_dropin "/etc/systemd/journald.conf.d/10-sop-retention.conf" "[Journal]
Storage=persistent
SystemMaxUse=500M
SystemKeepFree=4G"
  run_cmd systemd-tmpfiles --create --prefix /var/log/journal
  run_cmd systemctl restart systemd-journald
else
  log "=== [B10] 已跳过 journald 持久化配置 ==="
fi

# 3. B7: 系统级硬件看门狗（/dev/watchdog）
if [ "$SKIP_HW_WATCHDOG" -eq 0 ]; then
  log "=== [B7] 配置系统级硬件看门狗（RuntimeWatchdogSec=120s） ==="
  if [ -e /dev/watchdog ] || [ "$DRY_RUN" -eq 1 ]; then
    write_dropin "/etc/systemd/system.conf.d/10-sop-watchdog.conf" "[Manager]
RuntimeWatchdogSec=120s
RebootWatchdogSec=5min"
    run_cmd systemctl daemon-reexec
  else
    log "  警告：未检测到 /dev/watchdog，跳过硬件看门狗配置"
  fi
else
  log "=== [B7] 已跳过系统级硬件看门狗配置 ==="
fi

# 4. B7: sop-orin 服务看门狗 drop-in（不覆盖用户自定义 User/路径）
if [ "$SKIP_SERVICE_WATCHDOG" -eq 0 ]; then
  log "=== [B7] 配置 sop-orin 服务看门狗 drop-in（WatchdogSec=120） ==="
  write_dropin "/etc/systemd/system/sop-orin.service.d/10-watchdog.conf" "[Service]
NotifyAccess=main
WatchdogSec=120"
  run_cmd systemctl daemon-reload
  run_cmd systemctl restart sop-orin
else
  log "=== [B7] 已跳过 sop-orin 服务看门狗配置 ==="
fi

# 5. B11: 海康 MVS GigE 驱动（默认不执行，须现场接相机后显式开启）
if [ "$DISABLE_MVS_GIGE" -eq 1 ]; then
  log "=== [B11] 卸载并禁用海康 GigE 驱动（7 个 D 状态 GEVThread0） ==="
  log "  警告：仅在现场接上 USB3 相机实测后执行；执行后请立刻跑 probe_stream.py 确认取流正常！"
  if [ -x /opt/MVS/driver/gige/driver_self_starting.sh ] || [ "$DRY_RUN" -eq 1 ]; then
    run_cmd bash /opt/MVS/driver/gige/driver_self_starting.sh 0
  fi
  if [ -f /opt/MVS/driver/gige/unload.sh ] || [ "$DRY_RUN" -eq 1 ]; then
    run_cmd bash /opt/MVS/driver/gige/unload.sh
  fi
  if lsmod 2>/dev/null | grep -q '^gevframegrabber' || [ "$DRY_RUN" -eq 1 ]; then
    run_cmd rmmod gevframegrabber
  fi
else
  log "=== [B11] 默认跳过 GigE 驱动卸载（仅现场接上 USB3 相机后再加 --disable-mvs-gige 执行） ==="
fi

# 6. 清理遗留空目录 /mnt/nvme/orin_edge
if [ "$SKIP_CLEANUP_NVME_DIR" -eq 0 ]; then
  log "=== 清理历史遗留空目录 /mnt/nvme/orin_edge ==="
  if [ -d /mnt/nvme/orin_edge ] || [ "$DRY_RUN" -eq 1 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      run_cmd rmdir /mnt/nvme/orin_edge
    elif [ -z "$(ls -A /mnt/nvme/orin_edge)" ]; then
      rmdir /mnt/nvme/orin_edge
      log "  已删除空目录 /mnt/nvme/orin_edge"
    else
      log "  警告：/mnt/nvme/orin_edge 非空，已保留，请人工检查"
    fi
  else
    log "  /mnt/nvme/orin_edge 已不存在，跳过"
  fi
fi

log "全部选定步骤执行完毕。"
