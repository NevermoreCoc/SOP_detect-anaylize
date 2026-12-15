"""运行时期望状态的持久化：哪个工位该在跑、是否暂停。

平台（看板 / PC）通过 /api/edge/.../live/start 与 /control 启动、暂停实时识别后，
这个状态必须能熬过 Orin 服务重启——否则服务一重启，看板再进来看到的就是“已停止”，
跟操作员上次配置的不一致。这里把“期望状态”落盘，edge.main 启动时由
LiveManager.restore 恢复，看板重连后读到的就是上次的状态。

文件在 platform_data/stations/<工位>/runtime.json：
  {"running": true/false, "paused": true/false, "by": "...", "updatedAt": "..."}

只记期望，不记瞬时的加载中 / 错误态——那些由运行时线程自己管理；这里也不做判定，
只做读写。工位配置与工艺版本的持久化各自走 config/ 与 workorder.json，不混进来。
"""
import datetime
import json
import threading

from edge.storage import read_json

LOCK = threading.Lock()      # 同一进程多接口并发写 runtime.json 时的互斥
FILE = 'runtime.json'


def now():
    """当前墙上时间，带时区的 ISO 字符串（秒精度），作为更新时间戳。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def _path(store, station_id):
    """该工位 runtime.json 的完整路径；复用 CycleStore.station_dir 的越界校验。"""
    return store.station_dir(station_id) / FILE


def _write(path, data):
    """原子写 JSON：先写 .tmp 再替换，中途失败不会留下半个文件让读侧解析不了。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def desired(store, station_id):
    """该工位的期望运行状态；从未下发过启动 / 停止则为 None（由调用方退回 autostart 默认）。

    文件缺失、损坏或内容不是对象时一律返回 None——读不到就当“没配置过”，不报错，
    避免一个写坏的状态文件把整个服务启动挡住。返回只含 running 与 paused 两个布尔值。
    """
    path = _path(store, station_id)
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    return {'running': bool(data.get('running', False)),
            'paused': bool(data.get('paused', False))}


def set_running(store, station_id, running, by='', paused=False):
    """记下某工位该不该在跑；停止时 paused 一并复位为 false（停了就无所谓暂停）。

    返回写入的完整记录，便于调用方核对。by 记录是谁触发的，写进文件留痕。
    """
    with LOCK:
        data = {'running': bool(running),
                'paused': bool(paused) if running else False,
                'by': str(by or ''), 'updatedAt': now()}
        _write(_path(store, station_id), data)
    return data


def set_paused(store, station_id, paused):
    """记下暂停位；保留原有的 running 与 by（暂停不改变“该不该跑”的意图）。

    正常流程里只有运行时真的在跑才会走到这里（control 接口会先校验），所以这里
    不重复校验运行态；文件不存在时按 running=true 写，保持“暂停依附于运行”的语义。
    直接读原始文件而不是走 desired（desired 只回 running/paused，会丢掉 by）。
    """
    with LOCK:
        path = _path(store, station_id)
        current = {}
        if path.exists():
            try:
                current = read_json(path)
            except (json.JSONDecodeError, OSError):
                current = {}
        if not isinstance(current, dict):
            current = {}
        data = {'running': bool(current.get('running', True)),
                'paused': bool(paused),
                'by': current.get('by', ''), 'updatedAt': now()}
        _write(path, data)
    return data
