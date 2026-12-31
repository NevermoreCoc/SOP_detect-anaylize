"""轮记录（sop.cycle.v1）：一个工位一轮一行，全部来自 Orin 上报，看板不重新判定。

Layout under platform_data/stations/<station>/:
  cycles.jsonl        Orin 上报的 live / replay 轮记录（追加，按 id 去重）
  keyframes/<cycle>/  该轮的证据帧

记录的 `result` 是 Orin 内核的结论（PASS→ok、FAIL→ng、INDETERMINATE→review）；
看板只读它，不写回、不改判。
"""
import datetime
import json
import threading
from pathlib import Path

from board.storage import read_jsonl

SCHEMA = 'sop.cycle.v1'
SOURCES = ('live', 'replay')
RESULTS = {'PASS': 'ok', 'FAIL': 'ng', 'INDETERMINATE': 'review'}


def append_line(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')


class CycleStore:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()

    def station_dir(self, station_id):
        if not station_id or any(c in station_id for c in '/\\.'):
            raise ValueError('无效的工位标识')
        return self.root / station_id

    def _file(self, station_id):
        return self.station_dir(station_id) / 'cycles.jsonl'

    # cycles ------------------------------------------------------------------
    def new_id(self, station_id, started_at):
        stamp = datetime.datetime.fromisoformat(started_at).strftime('%Y%m%d-%H%M%S')
        return f'{station_id}-{stamp}-{datetime.datetime.now().strftime("%f")[:4]}'

    def append(self, record):
        if record.get('source') not in SOURCES:
            raise ValueError(f'轮记录的 source 必须是 {SOURCES} 之一')
        if record.get('kernelStatus') not in RESULTS or record.get('result') != RESULTS[record['kernelStatus']]:
            raise ValueError('轮记录的内核状态与结果不一致')
        with self.lock:
            append_line(self._file(record['station']), record)
        return record

    def ingest(self, record):
        """Append an edge cycle once; retries with identical content are harmless."""
        with self.lock:
            existing = next((r for r in self.cycles(record.get('station', '')) if r.get('id') == record.get('id')),
                            None)
            if existing is not None:
                if existing != record:
                    raise ValueError(f'轮 {record.get("id")} 已存在，且内容不同')
                return existing
            return self.append(record)

    def cycles(self, station_id, sources=SOURCES):
        """Records of the given sources, oldest first."""
        return sorted((r for r in read_jsonl(self._file(station_id)) if r.get('source') in sources),
                      key=lambda r: datetime.datetime.fromisoformat(r['startedAt'].replace('Z', '+00:00')).astimezone())

    def find(self, station_id, cycle_id):
        for record in self.cycles(station_id):
            if record['id'] == cycle_id:
                return record
        raise KeyError(f'轮 {cycle_id}')

    def keyframe_dir(self, station_id, cycle_id):
        if not cycle_id.startswith(f'{station_id}-') or any(c in cycle_id for c in '/\\') or '..' in cycle_id:
            raise ValueError('无效的轮编号')
        return self.station_dir(station_id) / 'keyframes' / cycle_id


def with_result(records):
    """页面用的轮记录：`effective` 就是内核结论（看板不覆写）。"""
    return [{**r, 'effective': r['result']} for r in records]
