"""轮记录（sop.cycle.v1）：一个工位每结束一轮写一行，另记上线版本变更。

文件都在 platform_data/stations/<工位>/ 下：
  cycles.jsonl        轮记录（只追加）
  deployments.jsonl   每次上线版本变更与每次运行时启动
  keyframes/<轮号>/   该轮的证据帧

职责与位置：记录由内核判定生成，结构与离线回放完全一致，边缘端自己不下结论——
内核 PASS → ok、FAIL → ng、INDETERMINATE → review；复核与合规统计在 PC / 看板侧做，
这里只管落盘与交给上报模块，不改判据也不重算结果。
"""
import datetime
import json
import secrets
import shutil
import threading
from pathlib import Path

from edge.storage import DATA, read_jsonl
SCHEMA = 'sop.cycle.v1'
SOURCES = ('live', 'replay')
RESULTS = {'PASS': 'ok', 'FAIL': 'ng', 'INDETERMINATE': 'review'}
END_REASONS = ('complete', 'idle_timeout', 'max_duration', 'manual', 'window_end', 'source_lost')
FAILED_STATUSES = ('missing', 'partial')
UNCERTAIN_STATUSES = ('review', 'unknown')


def now():
    """当前墙上时间，带时区的 ISO 字符串（秒精度），用于上线记录的时间戳。"""
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def append_line(path, record):
    """把一条记录追加成一行 JSON（LF 结尾）；父目录不存在就建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')


class CycleStore:
    """单个服务进程内的轮记录存储：按工位分目录，读写都加锁（同进程多线程安全）。

    参数：root 工位数据根目录，缺省 platform_data/stations。
    用 RLock 而不是 Lock，因为 ingest 会在持锁期间调用 append / cycles，
    这把锁也保护 deployments.jsonl 的追加。
    """

    def __init__(self, root=DATA / 'stations'):
        self.root = Path(root)
        self.lock = threading.RLock()

    def station_dir(self, station_id):
        """工位数据目录；异常：工位标识为空或含路径分隔符、点号时抛 ValueError（防止越界写）。"""
        if not station_id or any(c in station_id for c in '/\\.'):
            raise ValueError('无效的工位标识')
        return self.root / station_id

    def _file(self, station_id):
        """该工位的轮记录文件路径。"""
        return self.station_dir(station_id) / 'cycles.jsonl'

    # 轮记录 ------------------------------------------------------------------
    def new_id(self, station_id, started_at):
        """造一个轮号：<工位>-<开始时间 YYYYmmdd-HHMMSS>-<4 位随机>，同秒多轮也不会撞号。"""
        stamp = datetime.datetime.fromisoformat(started_at).strftime('%Y%m%d-%H%M%S')
        return f'{station_id}-{stamp}-{secrets.token_hex(2)}'

    def append(self, record):
        """追加一条轮记录并原样返回；异常：source 不是 live / replay 时抛 ValueError。"""
        if record.get('source') not in SOURCES:
            raise ValueError(f'轮记录的 source 必须是 {SOURCES} 之一')
        with self.lock:
            append_line(self._file(record['station']), record)
        return record

    def ingest(self, record):
        """接一条外部轮记录：同号同内容视为重试直接忽略，同号不同内容则拒绝。

        参数：record 符合 sop.cycle.v1 的整条记录。返回：已存在的或新写入的记录。
        异常：同号但内容不同时抛 ValueError——轮记录不可改，冲突必须暴露出来。
        """
        with self.lock:
            existing = next((r for r in self.cycles(record.get('station', '')) if r.get('id') == record.get('id')), None)
            if existing is not None:
                if existing != record:
                    raise ValueError(f'轮 {record.get("id")} 已存在，且内容不同')
                return existing
            return self.append(record)

    def cycles(self, station_id, sources=SOURCES):
        """取该工位的轮记录，按开始时间从早到晚；默认只取 live / replay 两种来源。"""
        return sorted((r for r in read_jsonl(self._file(station_id)) if r['source'] in sources),
                      key=lambda r: r['startedAt'])

    def find(self, station_id, cycle_id):
        """按轮号找一条记录；异常：找不到时抛 KeyError（上报时据此判为“本机没有这条轮”）。"""
        for record in self.cycles(station_id):
            if record['id'] == cycle_id:
                return record
        raise KeyError(f'轮 {cycle_id}')

    def keyframe_dir(self, station_id, cycle_id):
        """该轮的关键帧目录。

        异常：轮号不以工位前缀开头、或含路径分隔符与 .. 时抛 ValueError——
        防止构造出来的轮号把文件写到别处去。
        """
        if not cycle_id.startswith(f'{station_id}-') or any(c in cycle_id for c in '/\\') or '..' in cycle_id:
            raise ValueError('无效的轮编号')
        return self.station_dir(station_id) / 'keyframes' / cycle_id

    def discard_keyframes(self, station_id, cycle_id):
        """删掉某轮的关键帧目录（文件不存在也不报错）。"""
        shutil.rmtree(self.keyframe_dir(station_id, cycle_id), ignore_errors=True)

    # 上线记录 ----------------------------------------------------------------
    def deployments(self, station_id):
        """该工位的上线记录流水，按写入顺序。"""
        return read_jsonl(self.station_dir(station_id) / 'deployments.jsonl')

    def add_deployment(self, station_id, kind, deploy, by='', note=''):
        """记一次上线变更：kind 说明是什么触发（runtime_start / receive / workorder / model 等）。

        参数：station_id 工位；kind 触发类型；deploy 当时的版本指针；by 操作人；note 备注。
        返回：写入的记录。这条流水是轮记录能追到版本的前提，所以每次变更都要写。
        """
        record = {'kind': kind, 'deploy': deploy, 'by': by, 'note': note, 'at': now()}
        with self.lock:
            append_line(self.station_dir(station_id) / 'deployments.jsonl', record)
        return record


def issue_matches(issue, step):
    """这条内核问题是否属于该步骤：检查项 id 要一致，且目标对得上（或任一方没指定目标）。"""
    if issue.get('label') != step['check']:
        return False
    return step.get('target') is None or issue.get('target_id') in (None, step['target'])


def steps_of(judgment, standards=None):
    """把内核判定拆成逐步事实：何时开始、何时首次显示完成、内核状态、是否失败、为什么。

    参数：judgment 已结束的内核判定；standards 检查项 id → 标准耗时（没数据就不给）。
    返回：每个节点一条字典，含 check/target/name/status/state/startS/completedS/durationS/
    standardS/outcome/need/reason/progress/confidence。
    这里只整理事实与口径映射，不重新判定：outcome 由内核状态与问题共同决定。
    """
    standards = standards or {}
    by_id = {o['id']: o for o in judgment['observations']}
    done_at = {}
    for snapshot in judgment['timeline']:
        for i, state in enumerate(snapshot['states']):
            if state == 'done':
                done_at.setdefault(i, snapshot['t'])
    confidence = {}
    for row in judgment.get('occurrences', []):
        value = row.get('confidence')
        if value is not None:   # 同一检查项多次出现时取最低置信度，别把不确定的证据说成确定
            confidence[row['step']] = min(value, confidence.get(row['step'], value))
    steps = []
    for i, node in enumerate(judgment['nodes']):
        starts = [by_id[o]['start_s'] for o in node.get('observations', []) if o in by_id]
        started, completed = (min(starts) if starts else None), done_at.get(i)
        status = node['final']['kernelStatus']['status']
        step = {'check': node['check'], 'target': node.get('target'), 'name': node['name'],
                'status': status, 'state': node['final']['state'],
                'startS': started, 'completedS': completed,
                'durationS': round(completed - started, 3) if started is not None and completed is not None
                and completed >= started else None,
                'standardS': standards.get(node['check'])}
        # 内核看不到的步骤（unknown/review）即使列成 missing 也只能算“不确定”，
        # 而顺序、测量、重复这类问题一旦出现就是确定的
        failed = status in FAILED_STATUSES or any(
            issue_matches(x, step) and (x.get('type') != 'missing_step' or status not in UNCERTAIN_STATUSES)
            for x in judgment['issues'])
        step['outcome'] = 'failed' if failed else ('uncertain' if status in UNCERTAIN_STATUSES else
                                                   ('done' if status == 'complete' else 'other'))
        facts = node.get('explain') or {}
        step.update(need=facts.get('need'), reason=facts.get('reason'), progress=facts.get('progress'))
        step['confidence'] = confidence.get(node['check'])
        steps.append(step)
    return steps


def standard_durations(recipe):
    """工艺里显式给出的标准耗时（检查项 id → 秒）；没给就不出现在结果里，绝不编造。"""
    return {c['id']: c['standardS'] for card in recipe['cards'] for c in card['checks']
            if isinstance(c.get('standardS'), (int, float))}


def build_record(judgment, *, station, source, recipe, binding, started_at, window, end_reason, cycle_id,
                 development_trust=(), run_id=None, keyframes=None, shift=None, video_sha=None, extra=None):
    """用一次已结束的内核判定拼出一条轮记录（sop.cycle.v1）。

    参数：judgment 已结束判定；station 工位；source 'live' / 'replay'；recipe/binding 当时用的版本；
    started_at 轮开始的墙上时间；window 轮窗口 {start_s, end_s}（流内秒数）；end_reason 结束原因；
    cycle_id 轮号；development_trust 开发期放行的检查项；run_id 关联的回放运行号；
    keyframes 关键帧索引；shift 班次；video_sha 录像指纹；extra 追加字段（工单、操作员、运行时参数等）。
    返回：可直接写盘与上报的记录字典。
    异常：source 不认识、end_reason 不认识、或判定还没结束（INDETERMINATE 以外的状态）时抛 ValueError。
    阶段标记（结果映射）只做翻译：PASS→ok、FAIL→ng、其余→review，不改内核结论。
    """
    if source not in SOURCES:
        raise ValueError(f'source 必须是 {SOURCES} 之一')
    if end_reason not in END_REASONS:
        raise ValueError(f'end_reason 必须是 {END_REASONS} 之一')
    if judgment['status'] not in RESULTS:
        raise ValueError(f'内核状态 {judgment["status"]} 不是已结束的判定')
    duration = round(window['end_s'] - window['start_s'], 3)
    started = datetime.datetime.fromisoformat(started_at)
    return {
        'schemaVersion': SCHEMA, 'id': cycle_id, 'station': station, 'source': source,
        'recipe': {'id': recipe['id'], 'version': recipe['version'], 'title': recipe.get('title')},
        'binding': {'id': binding['id'], 'version': binding['version']},
        'developmentTrust': sorted(development_trust),
        'startedAt': started.isoformat(timespec='seconds'),
        'endedAt': (started + datetime.timedelta(seconds=duration)).isoformat(timespec='seconds'),
        'durationS': duration, 'shift': shift, 'window': {'start_s': window['start_s'], 'end_s': window['end_s']},
        'videoSha256': video_sha, 'runId': run_id, 'endReason': end_reason,
        'kernelStatus': judgment['status'], 'result': RESULTS[judgment['status']],
        'steps': steps_of(judgment, standard_durations(recipe)),
        'issues': [{k: i.get(k) for k in ('type', 'label', 'target_id', 'message')} for i in judgment['issues']],
        'order': judgment.get('order'),
        'keyframes': keyframes or {},
        **(extra or {}),
    }
