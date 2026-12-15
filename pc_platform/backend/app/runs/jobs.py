"""Background jobs of the platform: training and benchmarks queued from the page, run one at a time.

Follows EricPomerantz/SOP (src/sopvision/jobs, commit 3f004fd): a job is a folder,
and requests name a fixed job kind with parameters, never a command.

    platform_data/jobs/<job id>/job.json       what to run and how far it got
                               log.txt        every step's output
                               progress.json  written by the step itself (job_progress.py)
                               cancel         present: stop the job

Each step is `python -u <script> <args>` in the project directory. Outputs go
to outputs/jobs/<job id>/ (not in git). A job left running when the service
stops is marked failed on the next start, its outputs may be half written.
"""
import datetime
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import app.training.job_progress as job_progress
import app.configs as sop_configs
import app.video.video_registry as video_registry
from app.project_config import ROOT

SCHEMA = 'sop.job.v1'
FINISHED = ('done', 'failed', 'cancelled')
IMGSZ = [320, 416, 512, 640, 800, 960]
ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')


def _now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def _write(path, data):
    tmp = Path(path).with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    tmp.replace(path)


class JobStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def folder(self, job_id):
        if not job_id or any(c in job_id for c in '/\\.'):
            raise ValueError('无效的任务编号')
        folder = self.root / job_id
        if not (folder / 'job.json').exists():
            raise KeyError(job_id)
        return folder

    def create(self, kind, title, params, steps, results, output, by):
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        job_id = f'{stamp}-{secrets.token_hex(2)}'
        folder = self.root / job_id
        folder.mkdir()
        job = {'schemaVersion': SCHEMA, 'id': job_id, 'kind': kind, 'title': title, 'params': params, 'by': by,
               'steps': steps, 'results': results, 'output': output, 'state': 'queued', 'step': 0,
               'createdAt': _now(), 'startedAt': None, 'endedAt': None, 'error': None}
        _write(folder / 'job.json', job)
        return job

    def get(self, job_id):
        return json.loads((self.folder(job_id) / 'job.json').read_text(encoding='utf-8'))

    def update(self, job_id, **changes):
        with self.lock:
            job = self.get(job_id)
            job.update(changes)
            _write(self.folder(job_id) / 'job.json', job)
            return job

    def list(self):
        jobs = [json.loads(p.read_text(encoding='utf-8')) for p in self.root.glob('*/job.json')]
        return sorted(jobs, key=lambda j: j['createdAt'] + j['id'], reverse=True)

    def next_queued(self):
        queued = [j for j in self.list() if j['state'] == 'queued']
        return min(queued, key=lambda j: j['createdAt'] + j['id']) if queued else None

    def progress_path(self, job_id):
        return self.folder(job_id) / 'progress.json'

    def progress(self, job_id):
        return job_progress.read(self.progress_path(job_id))

    def log_path(self, job_id):
        return self.folder(job_id) / 'log.txt'

    def log_tail(self, job_id, max_bytes=12000):
        path = self.log_path(job_id)
        if not path.exists():
            return ''
        with path.open('rb') as handle:
            handle.seek(max(0, path.stat().st_size - max_bytes))
            text = handle.read().decode('utf-8', errors='replace')
        # Progress bars rewrite one line with carriage returns and terminal codes: keep the last state, no codes.
        text = ANSI.sub('', text)
        return '\n'.join(line.split('\r')[-1] for line in text.replace('\r\n', '\n').split('\n'))

    def cancel(self, job_id):
        job = self.get(job_id)
        if job['state'] in FINISHED:
            raise ValueError('任务已经结束')
        if job['state'] == 'queued':
            return self.update(job_id, state='cancelled', endedAt=_now(), error='排队时取消')
        (self.folder(job_id) / 'cancel').write_text('', encoding='utf-8')
        return job

    def cancel_requested(self, job_id):
        return (self.folder(job_id) / 'cancel').exists()

    def recover(self):
        """Jobs left running by a stopped service: their outputs may be half written."""
        for job in self.list():
            if job['state'] == 'running':
                self.update(job['id'], state='failed', endedAt=_now(), error='服务重启，任务被中断，输出可能不完整')


# ── job kinds: what a request may ask for ──────────────────────────────────────

def _rel(path, root=ROOT):
    """Path relative to the project (steps run there), with forward slashes."""
    path, root = Path(path).resolve(), Path(root).resolve()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def datasets(root=ROOT):
    """Training datasets (data/*/data.yaml), split into box detection and keypoint sets."""
    out = []
    for path in sorted((root / 'data').glob('*/data.yaml')):
        text = path.read_text(encoding='utf-8')
        replay = 'val: images/train' in text
        out.append({'path': _rel(path, root), 'kind': 'keypoints' if 'kpt_shape' in text else 'detector',
                    'note': '验证集与训练集相同，只是训练回看' if replay else '验证集取自同一录像的另一时间段'})
    return out


def weights(configs=sop_configs.CONFIG_ROOT, root=ROOT):
    """Model weights a benchmark may use: the published bindings' models and trained outputs."""
    found = {}
    for path in sorted((Path(configs) / 'bindings').glob('*/v*.json')):
        binding = json.loads(path.read_text(encoding='utf-8'))
        for name, spec in (binding.get('models') or {}).items():
            if spec.get('weights') and (root / spec['weights']).exists():
                found[spec['weights']] = f'{binding["id"]} · {name}'
    for path in sorted((root / 'outputs').glob('*/fit/weights/last.pt')) + sorted((root / 'outputs/jobs').glob('*/fit/weights/last.pt')):
        found.setdefault(_rel(path, root), _rel(path.parents[2], root))
    return [{'path': p, 'label': label} for p, label in found.items()]


@dataclass
class Kind:
    title: str
    params: list            # [{name, label, type: choice|int, choices?/min/max, default, help}]
    build: callable         # (params, output dir) -> (title, steps, results)
    note: str = ''
    options: callable = field(default=lambda ctx: {})


def _choice(params, spec, ctx_options):
    value = params.get(spec['name'], spec.get('default'))
    choices = ctx_options.get(spec['name']) or spec.get('choices') or []
    allowed = [c['value'] if isinstance(c, dict) else c for c in choices]
    if value not in allowed:
        raise ValueError(f'{spec["label"]}须从列表中选择')
    return value


def _int(params, spec):
    try:
        value = int(params.get(spec['name'], spec.get('default')))
    except (TypeError, ValueError):
        raise ValueError(f'{spec["label"]}须是整数')
    if not spec['min'] <= value <= spec['max']:
        raise ValueError(f'{spec["label"]}须在 {spec["min"]}～{spec["max"]}')
    return value


def _train(script, kind):
    def build(p, output):
        steps = [{'name': '训练', 'argv': [script, 'train', '--data', p['data'], '--epochs', str(p['epochs']),
                                          '--imgsz', str(p['imgsz']), '--output', output]}]
        results = {'权重': f'{output}/fit/weights/last.pt', '训练说明': f'{output}/training.json'}
        return f'训练{kind} · {Path(p["data"]).parent.name} · {p["epochs"]} 轮', steps, results
    return build


def model_name(weights):
    """outputs/<name>/fit/weights/last.pt → <name>; otherwise the file name."""
    parts = Path(weights).parts
    return parts[-4] if len(parts) >= 4 and parts[-3:-1] == ('fit', 'weights') else Path(weights).name


def _bench(p, output):
    steps = [{'name': '测速', 'argv': ['app/training/benchmark_models.py', '--weights', p['weights'], '--video', p['video'],
                                      '--frames', str(p['frames']), '--imgsz', str(p['imgsz']),
                                      '--output', f'{output}/benchmark.json']}]
    return f'模型测速 · {model_name(p["weights"])} · {p["imgsz"]}', steps, {'测速报告': f'{output}/benchmark.json'}


def _dataset_choices(kind):
    return lambda ctx: {'data': [{'value': d['path'], 'label': f'{d["path"]}（{d["note"]}）'}
                                 for d in datasets(ctx['root']) if d['kind'] == kind]}


def _bench_choices(ctx):
    videos = video_registry.load_registry(ctx['registry']).get('videos', [])
    return {'weights': [{'value': w['path'], 'label': w['label']} for w in weights(ctx['configs'], ctx['root'])],
            'video': [{'value': _rel(video_registry.video_file(v, ctx['root']), ctx['root']), 'label': f'{Path(v["path"]).name} · {v["source"]}'}
                      for v in videos if video_registry.video_file(v, ctx['root']).exists()]}


TRAIN_PARAMS = [
    {'name': 'data', 'label': '数据集', 'type': 'choice', 'help': '来自 data/*/data.yaml；同一录像的数据只能做开发诊断，不代表准确率'},
    {'name': 'epochs', 'label': '训练轮数', 'type': 'int', 'min': 1, 'max': 300, 'default': 80,
     'help': '本机只有 CPU，轮数越多越慢；小数据集 60～100 轮通常足够'},
    {'name': 'imgsz', 'label': '输入尺寸', 'type': 'choice', 'choices': IMGSZ, 'default': 640,
     'help': '越大越能看清小物体（如笔头），但训练和推理都更慢'}]

KINDS = {
    'train-detector': Kind('训练框检测模型', TRAIN_PARAMS, _train('app/training/train_box_detector.py', '框检测'),
                           '从本地 YOLO11n 权重微调，如扳头模型。不会改动已发布的工位绑定，用新模型需另行登记。',
                           _dataset_choices('detector')),
    'train-keypoints': Kind('训练关键点模型', TRAIN_PARAMS, _train('app/training/train_pen_keypoints.py', '关键点'),
                            '笔头／笔尾关键点（YOLO11n-pose）。不会改动已发布的工位绑定，用新模型需另行登记。',
                            _dataset_choices('keypoints')),
    'bench-model': Kind('模型测速', [
        {'name': 'weights', 'label': '模型', 'type': 'choice', 'help': '已发布工位绑定里的模型，以及训练出的权重'},
        {'name': 'video', 'label': '录像', 'type': 'choice', 'help': '从这段登记过的录像里均匀取画面'},
        {'name': 'frames', 'label': '画面数', 'type': 'int', 'min': 10, 'max': 1000, 'default': 100,
         'help': '取多少帧来计时，越多结果越稳'},
        {'name': 'imgsz', 'label': '输入尺寸', 'type': 'choice', 'choices': IMGSZ, 'default': 640,
         'help': '与实际使用的尺寸一致才有参考价值'}],
        _bench, '在本机 CPU 上测 model.predict 的耗时（不含解码），用于选型硬件；不是准确率。', _bench_choices),
}


def kind_catalog(kinds, ctx):
    out = {}
    for name, kind in kinds.items():
        options = kind.options(ctx)
        out[name] = {'title': kind.title, 'note': kind.note,
                     'params': [{**p, **({'choices': options[p['name']]} if p['name'] in options else
                                         {'choices': [{'value': c, 'label': str(c)} for c in p['choices']]} if 'choices' in p else {})}
                                for p in kind.params]}
    return out


def create_job(store, kinds, ctx, kind_name, params, by):
    by = str(by or '').strip()
    if not by:
        raise ValueError('请填写发起人姓名')
    kind = kinds.get(kind_name)
    if kind is None:
        raise ValueError(f'不支持的任务种类：{kind_name!r}')
    params = params if isinstance(params, dict) else {}
    options = kind.options(ctx)
    clean = {spec['name']: (_int(params, spec) if spec['type'] == 'int' else _choice(params, spec, options))
             for spec in kind.params}
    job = store.create(kind_name, '', clean, [], {}, '', by)
    output = f'outputs/jobs/{job["id"]}'
    title, steps, results = kind.build(clean, output)
    return store.update(job['id'], title=title, steps=steps, results=results, output=output)


# ── the runner ─────────────────────────────────────────────────────────────────

def _kill(proc):
    if proc.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True)
    else:
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_job(store, job_id, cwd=ROOT, poll=0.5):
    job = store.update(job_id, state='running', startedAt=_now())
    env = {**os.environ, 'PYTHONPATH': str(ROOT) + os.pathsep + os.environ.get('PYTHONPATH', ''),
           job_progress.ENV: str(store.progress_path(job_id)), 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
    with store.log_path(job_id).open('ab') as log:
        for index, step in enumerate(job['steps']):
            store.update(job_id, step=index)
            log.write(f'== {step["name"]}：{" ".join(step["argv"])}\n'.encode('utf-8'))
            log.flush()
            proc = subprocess.Popen([sys.executable, '-u', *step['argv']], cwd=cwd, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, creationflags=flags, start_new_session=os.name != 'nt')
            while proc.poll() is None:
                if store.cancel_requested(job_id):
                    _kill(proc)
                    return store.update(job_id, state='cancelled', endedAt=_now(), error='已取消')
                time.sleep(poll)
            if proc.returncode != 0:
                tail = [line for line in store.log_tail(job_id, 4000).splitlines() if line.strip()][-3:]
                return store.update(job_id, state='failed', endedAt=_now(),
                                    error=f'{step["name"]}失败（退出码 {proc.returncode}）：' + ' / '.join(tail))
    return store.update(job_id, state='done', endedAt=_now(), step=len(job['steps']))


class JobRunner:
    """One background thread taking queued jobs in order."""

    def __init__(self, store, cwd=ROOT, poll=0.5):
        self.store, self.cwd, self.poll = store, cwd, poll
        self.wake = threading.Event()
        self.stopping = False
        self.thread = None

    def start(self):
        self.store.recover()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def submit(self):
        self.wake.set()

    def stop(self):
        self.stopping = True
        self.wake.set()

    def loop(self):
        while not self.stopping:
            job = self.store.next_queued()
            if job is None:
                self.wake.wait(2)
                self.wake.clear()
                continue
            try:
                run_job(self.store, job['id'], self.cwd, self.poll)
            except Exception as error:  # noqa: BLE001 - a broken job must not stop the queue
                self.store.update(job['id'], state='failed', endedAt=_now(), error=f'任务无法执行：{error}')
