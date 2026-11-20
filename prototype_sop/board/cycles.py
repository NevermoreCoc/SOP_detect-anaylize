"""Cycle records (sop.cycle.v1): one line per finished cycle of a station, plus reviews and deployments.

Layout under platform_data/stations/<station>/:
  cycles.jsonl        live and replay cycles (append-only)
  synthetic.jsonl     synthetic demo cycles, kept apart so they can be cleared and never mix into real data
  reviews.jsonl       review verdicts on cycles (append-only; a revocation is a new line)
  deployments.jsonl   every change of the versions the station runs, and every runtime start
  keyframes/<cycle>/  evidence frames of live cycles

A record is built from a kernel judgment — the same structure the replay page
uses (run_pipeline.rejudge) — so the board never decides a result itself.
Result: kernel PASS → ok, FAIL → ng, INDETERMINATE → review. A review verdict
overrides the kernel result in statistics (user decision 2026-11-19); the
original stays in the record.
"""
import datetime
import json
import secrets
import shutil
import threading
from pathlib import Path

from prototype_sop.platform_store import DATA, read_jsonl

SCHEMA = 'sop.cycle.v1'
SOURCES = ('live', 'replay', 'synthetic')
RESULTS = {'PASS': 'ok', 'FAIL': 'ng', 'INDETERMINATE': 'review'}
VERDICTS = ('ok', 'ng')
END_REASONS = ('complete', 'idle_timeout', 'max_duration', 'manual', 'window_end', 'source_lost')
FAILED_STATUSES = ('missing', 'partial')
UNCERTAIN_STATUSES = ('review', 'unknown')


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def append_line(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')


class CycleStore:
    def __init__(self, root=DATA / 'stations'):
        self.root = Path(root)
        self.lock = threading.RLock()

    def station_dir(self, station_id):
        if not station_id or any(c in station_id for c in '/\\.'):
            raise ValueError('无效的工位标识')
        return self.root / station_id

    def _file(self, station_id, source):
        return self.station_dir(station_id) / ('synthetic.jsonl' if source == 'synthetic' else 'cycles.jsonl')

    # cycles ------------------------------------------------------------------
    def new_id(self, station_id, started_at):
        stamp = datetime.datetime.fromisoformat(started_at).strftime('%Y%m%d-%H%M%S')
        return f'{station_id}-{stamp}-{secrets.token_hex(2)}'

    def append(self, record):
        if record.get('source') not in SOURCES:
            raise ValueError(f'轮记录的 source 必须是 {SOURCES} 之一')
        with self.lock:
            append_line(self._file(record['station'], record['source']), record)
        return record

    def cycles(self, station_id, sources=SOURCES):
        """Records of the given sources, oldest first."""
        found = []
        if 'live' in sources or 'replay' in sources:
            found += [r for r in read_jsonl(self._file(station_id, 'live')) if r['source'] in sources]
        if 'synthetic' in sources:
            found += read_jsonl(self._file(station_id, 'synthetic'))
        return sorted(found, key=lambda r: r['startedAt'])

    def find(self, station_id, cycle_id):
        for record in self.cycles(station_id):
            if record['id'] == cycle_id:
                return record
        raise KeyError(f'轮 {cycle_id}')

    def clear_synthetic(self, station_id):
        with self.lock:
            path = self._file(station_id, 'synthetic')
            count = len(read_jsonl(path))
            path.unlink(missing_ok=True)
            return count

    def keyframe_dir(self, station_id, cycle_id):
        if not cycle_id.startswith(f'{station_id}-') or any(c in cycle_id for c in '/\\') or '..' in cycle_id:
            raise ValueError('无效的轮编号')
        return self.station_dir(station_id) / 'keyframes' / cycle_id

    def discard_keyframes(self, station_id, cycle_id):
        shutil.rmtree(self.keyframe_dir(station_id, cycle_id), ignore_errors=True)

    # reviews -----------------------------------------------------------------
    def reviews(self, station_id):
        return read_jsonl(self.station_dir(station_id) / 'reviews.jsonl')

    def add_review(self, station_id, cycle_id, verdict, by, note='', cause=None):
        if verdict not in VERDICTS:
            raise ValueError(f'复核结论必须是 {VERDICTS} 之一')
        if not str(by or '').strip():
            raise ValueError('请填写复核人')
        self.find(station_id, cycle_id)
        with self.lock:
            records = self.reviews(station_id)
            record = {'type': 'review', 'n': len(records) + 1, 'cycle': cycle_id, 'verdict': verdict,
                      'by': by.strip(), 'note': note, 'cause': cause, 'at': now()}
            append_line(self.station_dir(station_id) / 'reviews.jsonl', record)
            return record

    def revoke_review(self, station_id, n, by, reason=''):
        if not str(by or '').strip():
            raise ValueError('请填写撤销人')
        with self.lock:
            records = self.reviews(station_id)
            target = next((r for r in records if r.get('type') == 'review' and r['n'] == n), None)
            if target is None:
                raise KeyError(f'复核记录 {n}')
            if n in revoked(records):
                raise ValueError('这条复核已经撤销')
            record = {'type': 'revoke', 'n': len(records) + 1, 'revokes': n, 'cycle': target['cycle'],
                      'by': by.strip(), 'reason': reason, 'at': now()}
            append_line(self.station_dir(station_id) / 'reviews.jsonl', record)
            return record

    # deployments -------------------------------------------------------------
    def deployments(self, station_id):
        return read_jsonl(self.station_dir(station_id) / 'deployments.jsonl')

    def add_deployment(self, station_id, kind, deploy, by='', note=''):
        record = {'kind': kind, 'deploy': deploy, 'by': by, 'note': note, 'at': now()}
        with self.lock:
            append_line(self.station_dir(station_id) / 'deployments.jsonl', record)
        return record


def revoked(records):
    return {r['revokes'] for r in records if r.get('type') == 'revoke'}


def active_reviews(records):
    """The latest non-revoked review of each cycle."""
    gone = revoked(records)
    latest = {}
    for r in records:
        if r.get('type') == 'review' and r['n'] not in gone:
            latest[r['cycle']] = r
    return latest


def with_reviews(records, reviews):
    """Cycle records with `review` (latest active verdict or None) and `effective` result."""
    latest = active_reviews(reviews)
    out = []
    for r in records:
        review = latest.get(r['id'])
        out.append({**r, 'review': review, 'effective': review['verdict'] if review else r['result']})
    return out


def issue_matches(issue, step):
    if issue.get('label') != step['check']:
        return False
    return step.get('target') is None or issue.get('target_id') in (None, step['target'])


def steps_of(judgment, standards=None):
    """Per-node step facts of a judgment: when it started and first showed done, kernel status, failure."""
    standards = standards or {}
    by_id = {o['id']: o for o in judgment['observations']}
    done_at = {}
    for snapshot in judgment['timeline']:
        for i, state in enumerate(snapshot['states']):
            if state == 'done':
                done_at.setdefault(i, snapshot['t'])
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
        # A step the kernel could not see (unknown/review) is uncertain even though it is listed as missing;
        # other issues on it (order, measurement, repeats) are definite.
        failed = status in FAILED_STATUSES or any(
            issue_matches(x, step) and (x.get('type') != 'missing_step' or status not in UNCERTAIN_STATUSES)
            for x in judgment['issues'])
        step['outcome'] = 'failed' if failed else ('uncertain' if status in UNCERTAIN_STATUSES else
                                                   ('done' if status == 'complete' else 'other'))
        facts = node.get('explain') or {}
        step.update(need=facts.get('need'), reason=facts.get('reason'), progress=facts.get('progress'))
        steps.append(step)
    return steps


def standard_durations(recipe):
    """Optional per-check standard seconds (`standardS`), never invented when absent."""
    return {c['id']: c['standardS'] for card in recipe['cards'] for c in card['checks']
            if isinstance(c.get('standardS'), (int, float))}


def build_record(judgment, *, station, source, recipe, binding, started_at, window, end_reason, cycle_id,
                 development_trust=(), run_id=None, keyframes=None, shift=None, video_sha=None, extra=None):
    """A cycle record from a closed kernel judgment of one cycle window."""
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
