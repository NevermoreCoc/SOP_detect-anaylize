"""PC 侧的下发留痕与报表：换型、工单、模型下发的每条结果，以及异常记录。

设计.md 4.2：Orin 的异常与状态由它上报；PC 这边记录的是自己发起的下发结果——
成功、被 Orin 拒绝、权重转换失败、下发工位时看板未同步，都留一行，供“异常记录”
和统计报表查看。异常记录不编造：只写下发接口实际返回的内容。

Layout under platform_data/stations/<station>/:
  dispatch.jsonl   每条下发：{kind: deploy|workorder|model|board, ok, by, target, error, at}
"""
import datetime
import json
import threading
from pathlib import Path

from app.storage import DATA, read_jsonl

KINDS = ('deploy', 'workorder', 'model', 'board')
FILE = 'dispatch.jsonl'


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


class ReportStore:
    def __init__(self, root=DATA / 'stations'):
        self.root = Path(root)
        self.lock = threading.RLock()

    def station_dir(self, station_id):
        if not station_id or any(c in station_id for c in '/\\.'):
            raise ValueError('无效的工位标识')
        return self.root / station_id

    def append(self, station_id, kind, ok, by='', target=None, error=None, note=''):
        if kind not in KINDS:
            raise ValueError(f'下发类型必须是 {KINDS} 之一')
        record = {'kind': kind, 'ok': bool(ok), 'by': str(by or '').strip() or None, 'target': target,
                  'error': str(error) if error else None, 'note': str(note or '').strip() or None, 'at': now()}
        with self.lock:
            path = self.station_dir(station_id) / FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8', newline='\n') as handle:
                handle.write(json.dumps({'station': station_id, **record}, ensure_ascii=False) + '\n')
        return {'station': station_id, **record}

    def events(self, station_id=None, kind=None, ok=None, start=None, end=None, limit=None):
        """下发记录，新的在后；按工位、类型、成败与时间筛选。"""
        if kind is not None and kind not in KINDS:
            raise ValueError(f'下发类型必须是 {KINDS} 之一')
        start, end = _moment(start), _moment(end)
        stations = [station_id] if station_id else sorted(p.name for p in self.root.glob('*') if p.is_dir())
        found = []
        for sid in stations:
            for record in read_jsonl(self.station_dir(sid) / FILE):
                t = _moment(record.get('at'))
                if (start and t < start) or (end and t >= end):
                    continue
                if kind is not None and record.get('kind') != kind:
                    continue
                if ok is not None and bool(record.get('ok')) != bool(ok):
                    continue
                found.append(record)
        found.sort(key=lambda r: r.get('at') or '')
        return found[-limit:] if limit else found


def _moment(value):
    if not value:
        return None
    try:
        moment = datetime.datetime.fromisoformat(str(value)[:-1] + '+00:00' if str(value).endswith('Z') else str(value))
    except ValueError:
        raise ValueError(f'时间格式不对：{value}')
    return moment if moment.tzinfo else moment.astimezone()


def summarize(events):
    """按类型和工位汇总下发结果；异常就是 `ok=false` 的记录。"""
    def group(key):
        rows = {}
        for e in events:
            row = rows.setdefault(key(e), {'key': key(e), 'total': 0, 'ok': 0, 'failed': 0})
            row['total'] += 1
            row['ok' if e['ok'] else 'failed'] += 1
        for row in rows.values():
            row['failRate'] = round(row['failed'] / row['total'], 4) if row['total'] else None
        return sorted(rows.values(), key=lambda r: (-r['failed'], r['key']))

    return {'totals': {'total': len(events), 'ok': sum(e['ok'] for e in events),
                       'failed': sum(not e['ok'] for e in events)},
            'byKind': group(lambda e: e['kind']), 'byStation': group(lambda e: e['station']),
            'exceptions': [e for e in events if not e['ok']]}
