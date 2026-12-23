"""Platform data on disk (not in git): facts cache, video previews and runs.

Layout under platform_data/:
  facts/<id>/            metadata.json (sop.facts.v1, with fingerprint and window) + one file per model
  previews/<sha>.webm    browser-playable preview of a registered recording (the original is never touched)
  runs/<run id>/         run.json, observations.jsonl, confirmations.jsonl, judgment.json, overlays.json,
                         frame_states.json (each check's condition per frame), keyframes/
  regressions/<id>/      regression.json: a candidate config compared with the published one on the regression set
Confirmations are append-only: a revocation is a new line.
"""
import datetime
import json
import secrets
import shutil
import threading
import time
from pathlib import Path

from app.project_config import ROOT

DATA = ROOT / 'platform_data'


def windows_retry(action, attempts=50, pause=0.01):
    """Run action, retrying briefly on PermissionError: on Windows a file being replaced
    cannot be opened, and a file open for reading cannot be replaced, for a moment."""
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def write_json(path, data):
    tmp = Path(path).with_suffix(Path(path).suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    windows_retry(lambda: tmp.replace(path))


def read_json(path):
    return json.loads(windows_retry(lambda: Path(path).read_text(encoding='utf-8')))


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    text = windows_retry(lambda: path.read_text(encoding='utf-8'))
    return [json.loads(line) for line in text.splitlines() if line.strip()]


class Store:
    def __init__(self, root=DATA):
        self.root = Path(root)
        self.lock = threading.RLock()
        for name in ('facts', 'previews', 'runs'):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    # facts cache -----------------------------------------------------------
    def find_facts(self, fingerprint, start_s, end_s):
        """A cached facts directory with the same inputs whose window covers [start_s, end_s]."""
        for meta_path in sorted((self.root / 'facts').glob('*/metadata.json')):
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('fingerprint') == fingerprint and meta['start_s'] <= start_s + 1e-6 and meta['end_s'] >= end_s - 1e-6:
                return meta_path.parent
        return None

    def new_facts_dir(self, video_sha, start_s, end_s):
        folder = self.root / 'facts' / f'{video_sha[:12]}_{start_s:g}-{end_s:g}_{secrets.token_hex(3)}'
        folder.mkdir(parents=True)
        return folder

    def register_facts(self, source_dir, meta, files):
        """Copy an existing facts directory into the cache with a fingerprinted manifest."""
        folder = self.new_facts_dir(meta['videoSha256'], meta['start_s'], meta['end_s'])
        for name in files:
            shutil.copy2(Path(source_dir) / name, folder / name)
        write_json(folder / 'metadata.json', meta)
        return folder

    # previews --------------------------------------------------------------
    def preview_path(self, video_sha):
        return self.root / 'previews' / f'{video_sha}.webm'

    # runs ------------------------------------------------------------------
    def run_dir(self, run_id):
        if not run_id or '/' in run_id or '\\' in run_id or run_id.startswith('.'):
            raise ValueError('无效的运行编号')
        folder = self.root / 'runs' / run_id
        if not (folder / 'run.json').exists():
            raise KeyError(run_id)
        return folder

    def create_run(self, run):
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        run_id = f'{stamp}-{secrets.token_hex(2)}'
        folder = self.root / 'runs' / run_id
        folder.mkdir(parents=True)
        (folder / 'keyframes').mkdir()
        run = {**run, 'id': run_id, 'createdAt': datetime.datetime.now().isoformat(timespec='seconds')}
        write_json(folder / 'run.json', run)
        return run

    def read_run(self, run_id):
        return read_json(self.run_dir(run_id) / 'run.json')

    def update_run(self, run_id, **changes):
        with self.lock:
            run = self.read_run(run_id)
            run.update(changes)
            write_json(self.run_dir(run_id) / 'run.json', run)
            return run

    def delete_run(self, run_id):
        """删除一条运行记录（回放数据、确认记录和关键帧）；录像、真值、缓存和回归记录保留。"""
        with self.lock:
            folder = self.run_dir(run_id)
            run = read_json(folder / 'run.json')
            if run.get('status') in ('queued', 'running'):
                raise ValueError('排队中或运行中的记录不能删除，请等它结束')
            windows_retry(lambda: shutil.rmtree(folder))

    def list_runs(self):
        runs = []
        for path in (self.root / 'runs').glob('*/run.json'):
            run = read_json(path)
            runs.append({k: run.get(k) for k in ('id', 'createdAt', 'status', 'stage', 'progress', 'error', 'window',
                                                  'trainingLineage', 'developmentTrust', 'shadow', 'intervalS',
                                                  'cycleStartObserved')}
                        | {'recipe': {k: run['recipe'][k] for k in ('id', 'version', 'title')},
                           'binding': {k: run['binding'][k] for k in ('id', 'version')},
                           'video': run['video'], 'result': run.get('result')})
        return sorted(runs, key=lambda r: r['createdAt'], reverse=True)

    def confirmations(self, run_id):
        """All confirmation records in order (including revocations)."""
        return read_jsonl(self.run_dir(run_id) / 'confirmations.jsonl')

    def append_confirmation(self, run_id, record):
        with self.lock:
            path = self.run_dir(run_id) / 'confirmations.jsonl'
            records = read_jsonl(path)
            record = {**record, 'n': len(records) + 1,
                      'at': datetime.datetime.now().isoformat(timespec='seconds')}
            with path.open('a', encoding='utf-8', newline='\n') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            return record
