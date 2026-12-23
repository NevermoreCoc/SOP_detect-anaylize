"""SOP PC 平台服务：工艺编排发布、录像离线运行、回放、真值评测、回归对比、规则试算、
模型本地试跑/测速，以及工位换型/工单/模型下发与异常报表。

判定在 app.kernel、识别在 app.recognition.recognition_engine、事实提取在
app.analysis.extract_video_facts；本服务只路由、排队运行、提供回放数据，并把换型/工单/
模型下发到 Orin（地址由 --edge 指定，页面保存的优先），同一份下发也送到看板（--board）。
单机单用户，没有账号（操作人靠手填）。

    python serve.py                                  # 本地运行全部功能
    python serve.py --edge station40=http://192.168.1.20:8780 --board http://192.168.1.10:8766
"""
import hashlib
import json
import os
import queue
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent          # backend/app
PROJECT = HERE.parent                           # backend
WEB = PROJECT.parent / 'frontend'               # 前端源码（含工位下发等全部页面）
sys.path.insert(0, str(PROJECT))

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import app.configs as sop_configs  # noqa: E402
import app.video.video_registry as video_registry  # noqa: E402
from app.analysis.extract_video_facts import extract  # noqa: E402
from app.runs import jobs as job_queue, pipeline as run_pipeline  # noqa: E402
from app.runs import judgment as platform_api, regression  # noqa: E402
from app.models import registry as model_registry  # noqa: E402
from app.publish import Drafts, publish  # noqa: E402
from app.storage import Store, read_jsonl  # noqa: E402
from app.recognition.recognition_engine import load_primitives, recognition_errors  # noqa: E402
from app.recognition.evaluate_recognition import DEFAULT_LINEAGE, lineage_fingerprints  # noqa: E402
import app.video.truth_timeline as truth_timeline  # noqa: E402
from app.video.truth_timeline import TruthStore  # noqa: E402

# 下发到 Orin / 看板的管理链路（合并版模块，保留不动）
from app.reporting import records as report_records  # noqa: E402
from app.station import connections, deploy  # noqa: E402
from app.station import control as station_control  # noqa: E402
from app.station import models as station_models  # noqa: E402
from app.station import stations as station_files  # noqa: E402
from app.station import workorders  # noqa: E402
from app.station import recording as station_recording  # noqa: E402
import app.video.edge_recordings as edge_recordings  # noqa: E402
from app import protocol  # noqa: E402
from app.station.deploy import parse_edges  # noqa: E402


class Worker:
    """Executes queued runs one at a time."""

    def __init__(self, store, extractor):
        self.store, self.extractor = store, extractor
        self.queue, self.thread = queue.Queue(), None

    def start(self):
        self.thread = threading.Thread(target=self.loop, name='run-worker', daemon=True)
        self.thread.start()

    def submit(self, run_id):
        self.queue.put(run_id)

    def stop(self):
        self.queue.put(None)

    def loop(self):
        while (run_id := self.queue.get()) is not None:
            try:
                run_pipeline.execute(self.store, run_id, self.extractor)
            except Exception:   # already recorded on the run as failed
                pass


def model_classes(binding, model):
    """Class names from a detector's weights (needs ultralytics)."""
    from ultralytics import YOLO
    spec = binding['models'][model]
    if spec.get('kind') != 'detector':
        raise ValueError(f'{model} 不是检测模型，没有类别表')
    return list(YOLO(str(sop_configs.ROOT / spec['weights'])).names.values())


def default_lineage_files():
    """Dataset and annotation records that name the recordings they were built from."""
    import glob
    return [p for pattern in DEFAULT_LINEAGE for p in sorted(glob.glob(str(sop_configs.ROOT / pattern), recursive=True))]


def create_app(store=None, registry=video_registry.REGISTRY, configs=sop_configs.CONFIG_ROOT, extractor=extract,
               start_worker=True, vocabulary=model_classes, truth=None, job_kinds=None, job_cwd=None, models=None,
               model_root=None, lineage_files=default_lineage_files, regression_set=regression.SET_PATH,
               edges=None, edge_token=None, board=None):
    store = store or Store()
    edge_token = os.environ.get('SOP_EDGE_TOKEN') if edge_token is None else edge_token
    edges = edges if isinstance(edges, connections.EdgeSettings) else \
        connections.EdgeSettings(store.root / 'edges.json', edges)
    board = board if isinstance(board, connections.BoardSettings) else \
        connections.BoardSettings(store.root / 'board.json', board)
    truth = truth or TruthStore()
    worker = Worker(store, extractor)
    jobs = job_queue.JobStore(store.root / 'jobs')
    kinds = job_kinds or job_queue.KINDS
    runner = job_queue.JobRunner(jobs, job_cwd or job_queue.ROOT)
    job_ctx = {'root': job_queue.ROOT, 'registry': Path(registry), 'configs': Path(configs)}
    drafts = Drafts(store.root)
    regressions = regression.Regressions(store.root)
    reports = report_records.ReportStore(store.root / 'stations')
    inbox_root = store.root / 'recordings_inbox'
    vocab_cache = {}
    models = models or model_registry.Models()
    model_root = Path(model_root or job_queue.ROOT)

    @asynccontextmanager
    async def lifespan(app):
        for r in store.list_runs():
            if r['status'] in ('queued', 'running'):
                store.update_run(r['id'], status='failed', error='服务重启，运行被中断，可以重试')
        if start_worker:
            worker.start()
            runner.start()
        yield
        worker.stop()
        runner.stop()

    app = FastAPI(title='SOP平台', lifespan=lifespan)
    app.state.store, app.state.worker, app.state.jobs = store, worker, jobs

    @app.exception_handler(ValueError)
    async def bad_request(request, error):
        return JSONResponse({'error': str(error)}, status_code=400)

    @app.exception_handler(KeyError)
    async def not_found(request, error):
        return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

    async def body(request):
        try:
            data = await request.json()
        except Exception:
            raise ValueError('请求内容不是有效的 JSON')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须是对象')
        return data

    # existing editor / synthetic replay ------------------------------------
    @app.get('/api/library')
    def library():
        return platform_api.library(configs)

    @app.post('/api/library/atoms')
    async def add_atom(request: Request):
        data = await body(request)
        atom_id, atom = sop_configs.add_atom(data.get('name'), data.get('description'), data.get('unit'), data.get('mode'),
                                             data.get('subject') or None, data.get('by'), data.get('subjectName'), configs)
        return {'id': atom_id, 'atom': atom, 'library': platform_api.library(configs)}

    @app.post('/api/validate')
    async def validate(request: Request):
        data = await body(request)
        errors = platform_api.validate(data['recipe'], data['binding'], platform_api.library(configs)['atoms'])
        warnings = []
        if not errors:
            errors, warnings = recognition_errors(data['recipe'], data['binding'])
        return {'errors': errors, 'warnings': warnings}

    @app.post('/api/evaluate')
    async def evaluate(request: Request):
        data = await body(request)
        return platform_api.evaluate_run(data['recipe'], data['binding'], data['run'], data['observations'],
                                         platform_api.library(configs)['atoms'])

    @app.post('/api/simulate')
    async def simulate(request: Request):
        data = await body(request)
        return platform_api.simulate(data['recipe'], data['binding'], data.get('case', 'normal'))

    @app.post('/api/reference')
    async def reference(request: Request):
        data = await body(request)
        return platform_api.reference(data['binding'], data['mode'])

    # configs and recordings -------------------------------------------------
    @app.get('/api/recognition/primitives')
    def primitives():
        return load_primitives()

    @app.get('/api/configs')
    def catalog():
        result = sop_configs.catalog(configs)
        for kind, entries in result.items():
            for entry in entries:
                entry['hasDraft'] = drafts.exists(kind, entry['id'])
        return result

    @app.get('/api/configs/{kind}/{config_id}/draft')
    def read_draft(kind: str, config_id: str):
        return drafts.load(kind, config_id)

    @app.put('/api/configs/{kind}/{config_id}/draft')
    async def save_draft(kind: str, config_id: str, request: Request):
        return drafts.save(kind, config_id, await body(request))

    @app.delete('/api/configs/{kind}/{config_id}/draft')
    def discard_draft(kind: str, config_id: str):
        drafts.delete(kind, config_id)
        return {'deleted': True}

    @app.post('/api/configs/publish')
    async def publish_configs(request: Request):
        data = await body(request)
        return publish(data.get('recipe'), data.get('binding'), data.get('by', ''), drafts, configs)

    @app.get('/api/layouts/{recipe_id}')
    def layout(recipe_id: str):
        return sop_configs.load_layout(recipe_id, configs)

    @app.put('/api/layouts/{recipe_id}')
    async def save_layout(recipe_id: str, request: Request):
        return sop_configs.save_layout(recipe_id, await body(request), configs)

    @app.get('/api/models/{binding_id}/{version}/{model}/classes')
    def classes(binding_id: str, version: int, model: str):
        binding = sop_configs.load('bindings', binding_id, version, configs)
        if model not in binding.get('models', {}):
            raise KeyError(model)
        key = (binding['models'][model].get('sha256'), model)
        if key not in vocab_cache:
            vocab_cache[key] = vocabulary(binding, model)
        return vocab_cache[key]

    @app.get('/api/configs/{kind}/{config_id}/{version}')
    def config(kind: str, config_id: str, version: str):
        return sop_configs.load(kind, config_id, None if version == 'latest' else int(version), configs)

    @app.get('/api/videos')
    def videos():
        entries = video_registry.load_registry(registry)['videos']
        return [{**v, 'preview': store.preview_path(v['sha256']).exists()} for v in entries]

    @app.post('/api/videos')
    async def register_video(request: Request):
        data = await body(request)
        sources = {s['id'] for b in sop_configs.catalog(configs)['bindings']
                   for s in sop_configs.load('bindings', b['id'], None, configs).get('sources', [])}
        if data.get('source') not in sources:
            raise ValueError(f'来源须是已发布工位绑定中的相机：{sorted(sources)}')
        return video_registry.register(data.get('path', ''), data['source'], data.get('by', ''), data.get('note', ''),
                                       registry, purpose=data.get('purpose'),
                                       lineage=used_for_training() if data.get('purpose') == 'test' else ())

    @app.get('/api/videos/{sha}/file')
    def video_file(sha: str):
        entry = video_registry.find(sha, registry)
        if entry is None:
            raise KeyError(sha)
        path = video_registry.video_file(entry)
        if not path.is_file():
            raise KeyError(sha)
        return FileResponse(path)

    @app.post('/api/videos/{sha}/purpose')
    async def video_purpose(sha: str, request: Request):
        data = await body(request)
        return video_registry.set_purpose(sha, data.get('purpose'), data.get('by', ''),
                                          used_for_training() if data.get('purpose') == 'test' else (), registry)

    def station_video_source(station_id):
        station = station_files.load(station_id, configs)
        _, binding = station_files.published(station, configs)
        return station_files.source_id(station, binding)

    @app.post('/api/stations/{station_id}/videos/import')
    async def import_station_video(station_id: str, request: Request, filename: str = '', by: str = '', note: str = ''):
        """把 PC 本机任意位置的录像流式上传并登记，供该工位相机源选择（支持 mkv 等格式）。"""
        source = await run_in_threadpool(station_video_source, station_id)
        suffix = Path(filename).suffix.lower()
        if suffix not in video_registry.VIDEO_EXTENSIONS:
            raise ValueError(f'不支持的录像格式：{suffix or "无扩展名"}（支持 {"、".join(video_registry.VIDEO_EXTENSIONS)}）')
        upload_dir = Path(store.root) / 'videos'
        upload_dir.mkdir(parents=True, exist_ok=True)
        tmp = upload_dir / f'upload-{os.getpid()}-{threading.get_ident()}.tmp'
        digest, size = hashlib.sha256(), 0
        try:
            with tmp.open('wb') as handle:
                async for chunk in request.stream():
                    if chunk:
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            if size <= 0:
                raise ValueError('录像文件为空')
            sha = digest.hexdigest()
            final = upload_dir / f'{sha}{suffix}'
            if not final.is_file() or final.stat().st_size != size:
                tmp.replace(final)
            elif tmp.exists():
                tmp.unlink()
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        entry = await run_in_threadpool(video_registry.ensure, final, source, by or 'PC', note, registry)
        return {'video': entry}

    @app.post('/api/stations/{station_id}/videos/link')
    async def link_station_video(station_id: str, request: Request):
        """直接登记 PC 本机某个路径的录像（不复制文件），供该工位相机源选择。"""
        data = await body(request)
        source = await run_in_threadpool(station_video_source, station_id)
        entry = await run_in_threadpool(video_registry.ensure, data.get('path', ''), source,
                                        data.get('by') or 'PC', data.get('note') or '', registry)
        return {'video': entry}

    def used_for_training():
        """Fingerprints that fed training or tuning: published bindings' model lineage and dataset records."""
        bindings = [sop_configs.load('bindings', b['id'], v, configs) for b in sop_configs.catalog(configs)['bindings']
                    for v in b['versions']]
        found = video_registry.binding_lineage(bindings)
        if lineage_files:
            found |= set(lineage_fingerprints([Path(p) for p in lineage_files()])[0])
        return found

    # runs ---------------------------------------------------------------------
    @app.post('/api/runs')
    async def create_run(request: Request):
        data = await body(request)
        run = run_pipeline.create_run(
            store, data['recipeId'], data.get('recipeVersion'), data['bindingId'], data.get('bindingVersion'),
            data['videoSha256'], data['start_s'], data['end_s'], data.get('developmentTrust', []),
            data.get('cycleStartObserved', True), registry=registry, configs=configs)
        worker.submit(run['id'])
        return {'id': run['id']}

    @app.get('/api/runs')
    def runs():
        return store.list_runs()

    @app.get('/api/runs/{run_id}')
    def run(run_id: str):
        folder = store.run_dir(run_id)
        judgment = folder / 'judgment.json'
        return {'run': store.read_run(run_id),
                'judgment': json.loads(judgment.read_text(encoding='utf-8')) if judgment.exists() else None}

    @app.delete('/api/runs/{run_id}')
    def delete_run(run_id: str):
        store.delete_run(run_id)
        return {'deleted': True, 'id': run_id}

    @app.post('/api/runs/{run_id}/retry')
    def retry(run_id: str):
        if store.read_run(run_id)['status'] != 'failed':
            raise ValueError('只有失败的运行可以重试')
        store.update_run(run_id, status='queued', error=None)
        worker.submit(run_id)
        return {'id': run_id}

    @app.get('/api/runs/{run_id}/video')
    def video(run_id: str):
        preview = store.preview_path(store.read_run(run_id)['video']['sha256'])
        if not preview.exists():
            raise HTTPException(404, '预览尚未生成')
        return FileResponse(preview, media_type='video/webm')

    @app.get('/api/runs/{run_id}/keyframes/{observation}.jpg')
    def keyframe(run_id: str, observation: str):
        path = store.run_dir(run_id) / 'keyframes' / f'{observation}.jpg'
        if '/' in observation or '\\' in observation or not path.exists():
            raise HTTPException(404, '没有该关键帧')
        return FileResponse(path, media_type='image/jpeg')

    @app.get('/api/runs/{run_id}/overlays')
    def overlays(run_id: str):
        path = store.run_dir(run_id) / 'overlays.json'
        return FileResponse(path, media_type='application/json') if path.exists() else []

    @app.get('/api/runs/{run_id}/confirmations')
    def confirmations(run_id: str):
        return read_jsonl(store.run_dir(run_id) / 'confirmations.jsonl')

    @app.post('/api/runs/{run_id}/confirmations')
    async def confirm(run_id: str, request: Request):
        data = await body(request)
        record, judgment = run_pipeline.add_confirmation(
            store, run_id, data.get('check'), data.get('start_s'), data.get('end_s'), data.get('completed'),
            data.get('by', ''), data.get('target') or None, data.get('note', ''), data.get('cause') or None)
        return {'record': record, 'judgment': judgment}

    @app.post('/api/runs/{run_id}/confirmations/{n}/revoke')
    async def revoke(run_id: str, n: int, request: Request):
        data = await body(request)
        record, judgment = run_pipeline.revoke_confirmation(store, run_id, n, data.get('by', ''), data.get('reason', ''))
        return {'record': record, 'judgment': judgment}

    # background jobs (training, benchmarks) ------------------------------------
    @app.get('/api/jobs/kinds')
    def job_kinds_catalog():
        return job_queue.kind_catalog(kinds, job_ctx)

    @app.get('/api/jobs')
    def list_jobs():
        return jobs.list()

    @app.post('/api/jobs')
    async def create_job(request: Request):
        data = await body(request)
        job = job_queue.create_job(jobs, kinds, job_ctx, data.get('kind'), data.get('params'), data.get('by'))
        runner.submit()
        return job

    @app.get('/api/jobs/{job_id}')
    def read_job(job_id: str):
        return {'job': jobs.get(job_id), 'progress': jobs.progress(job_id), 'log': jobs.log_tail(job_id)}

    @app.post('/api/jobs/{job_id}/cancel')
    def cancel_job(job_id: str):
        return jobs.cancel(job_id)

    # regression comparison: published configs vs a candidate on the regression set ------
    def queue_case_run(recipe, binding, shadow, case):
        args = (store, recipe, binding, case['videoSha256'], case['start_s'], case['end_s'], [],
                case.get('cycleStartObserved', True), case.get('intervalS', 0.1), registry)
        run = run_pipeline.queue_run(*args, shadow=shadow) if shadow else run_pipeline.queue_run(*args)
        worker.submit(run['id'])
        return run

    def latest(kind, config_id):
        return sop_configs.load(kind, config_id, None, configs)

    @app.get('/api/regression/set')
    def regression_cases(recipe: str):
        return regression.cases_for(regression.load_set(regression_set), recipe)

    @app.get('/api/regressions')
    def regression_list():
        out = []
        for record in regressions.list():
            result = regression.report(regressions, store, record['id'], run_pipeline.recognition_judgment)
            out.append({k: record[k] for k in ('id', 'createdAt', 'by', 'recipeId', 'baseline', 'candidate')}
                       | {'finished': result['finished'], 'summary': regression.summary_line(result)})
        return out

    @app.post('/api/regressions')
    async def regression_start(request: Request):
        data = await body(request)
        recipe_id = data.get('recipeId')
        cases = regression.cases_for(regression.load_set(regression_set), recipe_id)
        binding_id = data.get('bindingId') or cases[0]['bindingId']
        base_recipe, base_binding = latest('recipes', recipe_id), latest('bindings', binding_id)
        base_label = f"已发布 工艺 v{base_recipe['version']} · 工位绑定 v{base_binding['version']}"
        candidate = data.get('candidate')
        if candidate == 'draft':
            has = {kind: drafts.exists(kind, cid) for kind, cid in (('recipes', recipe_id), ('bindings', binding_id))}
            if not any(has.values()):
                raise ValueError('当前工艺和工位绑定都没有草稿，没有可对比的改动')
            cand_recipe = drafts.load('recipes', recipe_id) if has['recipes'] else base_recipe
            cand_binding = drafts.load('bindings', binding_id) if has['bindings'] else base_binding
            changed = '、'.join(n for n, k in (('工艺', 'recipes'), ('工位绑定', 'bindings')) if has[k])
            label, is_draft = f"草稿（{changed}有改动，基于{base_label[3:]}）", True
        elif isinstance(candidate, dict):
            cand_recipe = sop_configs.load('recipes', recipe_id, int(candidate['recipeVersion']), configs)
            cand_binding = sop_configs.load('bindings', binding_id, int(candidate['bindingVersion']), configs)
            label, is_draft = f"工艺 v{cand_recipe['version']} · 工位绑定 v{cand_binding['version']}", False
        else:
            raise ValueError('候选须是草稿，或指定工艺与工位绑定的版本')
        return regression.start(regressions, store, regression.load_set(regression_set), recipe_id,
                                (base_recipe, base_binding, base_label), (cand_recipe, cand_binding, label, is_draft),
                                data.get('by', ''), queue_case_run)

    @app.get('/api/regressions/{regression_id}')
    def regression_read(regression_id: str):
        return regression.report(regressions, store, regression_id, run_pipeline.recognition_judgment)

    @app.get('/api/compare')
    def compare_two(a: str, b: str):
        return regression.compare_runs(store, a, b, run_pipeline.recognition_judgment)

    # model registry, trial run, putting a model into a binding draft -----------
    def registered_videos():
        return video_registry.load_registry(registry).get('videos', [])

    def scanned(paths):
        found = {m['path']: m for m in model_registry.scan(configs, model_root)}
        if not isinstance(paths, list) or not paths or len(paths) > 2:
            raise ValueError('请选择一到两个模型')
        missing = [p for p in paths if p not in found or not found[p]['exists']]
        if missing:
            raise ValueError(f'不在模型列表里：{"、".join(map(str, missing))}')
        return [found[p] for p in paths]

    @app.get('/api/models')
    def model_list():
        return {'models': model_registry.scan(configs, model_root),
                'videos': [{'sha256': v['sha256'], 'name': Path(v['path']).name, 'source': v['source']}
                           for v in registered_videos()]}

    @app.get('/api/models/classes')
    async def model_class_names(path: str):
        [model] = scanned([path])
        return await run_in_threadpool(models.names, model_root / model['path'], model['sha256'])

    @app.post('/api/models/trial')
    async def model_trial(request: Request):
        data = await body(request)
        entries = scanned(data.get('weights'))
        entry = next((v for v in registered_videos() if v['sha256'] == data.get('video')), None)
        if entry is None:
            raise ValueError('请选择已登记的录像')
        conf = data.get('conf', 0.25)
        if not isinstance(conf, (int, float)) or not 0.01 <= conf <= 0.95:
            raise ValueError('置信度阈值须在 0.01～0.95')
        t = data.get('t')
        if t is not None and not isinstance(t, (int, float)):
            raise ValueError('时刻须是秒数')
        return await run_in_threadpool(model_registry.trial, models, entries, video_registry.video_file(entry, model_root), t, conf,
                                     model_root)

    @app.post('/api/models/registration')
    async def model_registration(request: Request):
        data = await body(request)
        binding, slot = data.get('binding'), data.get('slot')
        if not isinstance(binding, dict) or not isinstance(binding.get('models'), dict):
            raise ValueError('需要工位绑定内容')
        if slot not in binding['models']:
            raise ValueError(f'工位绑定没有模型位置 {slot}')
        [model] = scanned([data.get('weights')])
        old = binding['models'][slot]
        names = await run_in_threadpool(models.names, model_root / model['path'], model['sha256'])
        old_file = model_root / str(old.get('weights', ''))
        old_names = None
        if old.get('kind') == 'keypoints' and old.get('weights') and old_file.is_file():
            old_names = await run_in_threadpool(models.names, old_file, old.get('sha256') or model_registry.file_sha256(old_file))
        spec, warnings = model_registry.registration(binding, slot, model, names, old_names, data.get('trainedOnVideos') or [],
                                                     {v['sha256']: v.get('purpose') for v in registered_videos()},
                                                     data.get('by', ''))
        return {'slot': slot, 'spec': spec, 'names': names, 'warnings': warnings}

    # reviewed step timelines (truth) -------------------------------------------
    def truth_view(run_id):
        run = store.read_run(run_id)
        if run['status'] != 'done':
            raise ValueError('运行完成后才能修正真值')
        judgment = json.loads((store.run_dir(run_id) / 'judgment.json').read_text(encoding='utf-8'))
        sha, window = run['video']['sha256'], run['window']
        latest = truth.read(sha, run['recipe']['id'])
        # Manual confirmations are people, not recognition: they seed the draft but are not scored.
        recognized = [o for o in judgment['observations'] if o['status'] != 'manual']
        return {'checks': truth_timeline.check_targets(run['recipe'], run['binding']), 'window': window,
                'truth': latest, 'versions': truth.versions(sha, run['recipe']['id']),
                'drafts': (drafts := truth_timeline.drafts(judgment['observations'], window)), 'draft': drafts['recognized'],
                'compare': truth_timeline.compare(latest['rows'], recognized, window, recognizable={
                    c['id'] for card in run['recipe']['cards'] for c in card['checks'] if c.get('recognition')})
                if latest else None,
                'trainingLineage': run.get('trainingLineage', [])}

    @app.get('/api/runs/{run_id}/truth')
    def read_truth(run_id: str):
        return truth_view(run_id)

    @app.post('/api/runs/{run_id}/truth')
    async def save_truth(run_id: str, request: Request):
        data = await body(request)
        run = store.read_run(run_id)
        if run['status'] != 'done':
            raise ValueError('运行完成后才能修正真值')
        rows = data.get('rows')
        if not isinstance(rows, list):
            raise ValueError('rows 须是列表')
        truth.save(run['video']['sha256'], run['recipe']['id'], run['recipe']['version'], run['window'], rows,
                   truth_timeline.check_targets(run['recipe'], run['binding']), data.get('by'), data.get('basedOn'),
                   data.get('note', ''), run_id)
        return truth_view(run_id)

    # stations, deployment and Orin connections -------------------------------
    @app.get('/api/stations')
    def station_list():
        rows = []
        for station_id in station_files.list_ids(configs):
            station = station_files.load(station_id, configs)
            address = edges.view(station_id)
            rows.append({'id': station_id, 'name': station.get('name', station_id),
                         'deploy': station.get('deploy'), 'source': station.get('source'),
                         'recording': station.get('recording'),
                         'errors': station_files.errors(station, configs),
                         'edge': bool(address['url']), 'edgeUrl': address['url'], 'edgeSource': address['source']})
        return {'stations': rows}

    @app.put('/api/stations/{station_id}/source')
    async def save_source(station_id: str, request: Request):
        source = await run_in_threadpool(station_files.save_source, station_id, await body(request), configs)
        station = station_files.load(station_id, configs)
        return {'source': source, 'errors': station_files.errors(station, configs)}

    @app.put('/api/stations/{station_id}/recording')
    async def save_recording(station_id: str, request: Request):
        saved = await run_in_threadpool(station_recording.save, station_id, await body(request), configs)
        station = station_files.load(station_id, configs)
        return {'recording': saved, 'errors': station_files.errors(station, configs)}

    # recordings pulled from Orin for annotation (data flywheel) ---------------
    @app.get('/api/recordings/settings')
    def recording_settings():
        return station_recording.view()

    @app.get('/api/recordings/orin')
    async def orin_recordings(station: str):
        station_files.load(station, configs)
        base = edges.get(station)
        if not base:
            raise ValueError('这个工位还没有配置 Orin 地址')
        return await run_in_threadpool(protocol.get, edge_recordings.edge_url(base, station, '/recordings'),
                                       token=edge_token)

    @app.get('/api/recordings/inbox')
    def recording_inbox(station: str):
        station_files.load(station, configs)
        return {'station': station, 'segments': edge_recordings.inbox(station, inbox_root)}

    @app.post('/api/recordings/pull')
    async def pull_recordings(request: Request):
        data = await body(request)
        station = str(data.get('station') or '')
        station_files.load(station, configs)
        base = edges.get(station)
        if not base:
            raise ValueError('这个工位还没有配置 Orin 地址')
        since = edge_recordings.wall(data['since']) if data.get('since') else None
        until = edge_recordings.wall(data['until']) if data.get('until') else None
        policy = {'results': data.get('results', station_recording.PULL_DEFAULTS['results']),
                  'okFraction': data.get('okFraction', station_recording.PULL_DEFAULTS['okFraction'])}
        margin = data.get('marginS', station_recording.PULL_DEFAULTS['marginS'])
        return await run_in_threadpool(edge_recordings.pull, base, station, policy, margin, since, until,
                                       edge_token, inbox_root)

    @app.post('/api/recordings/register')
    async def register_recording(request: Request):
        data = await body(request)
        station_id = str(data.get('station') or '')
        station = station_files.load(station_id, configs)
        _, binding = station_files.published(station, configs)
        purpose = data.get('purpose')
        return await run_in_threadpool(
            edge_recordings.register, station_id, str(data.get('file') or ''), purpose, str(data.get('by') or ''),
            station_files.source_id(station, binding), used_for_training() if purpose == 'test' else (),
            inbox_root, registry)

    @app.post('/api/recordings/run')
    async def run_recording_cycle(request: Request):
        """为收件箱里已登记的一段录像、按其中一轮的录像内时间窗建一次运行（接上回放与真值标注）。"""
        data = await body(request)
        station_id = str(data.get('station') or '')
        station = station_files.load(station_id, configs)
        entry = next((r for r in edge_recordings.inbox(station_id, inbox_root) if r['file'] == data.get('file')), None)
        if entry is None:
            raise KeyError(f'收件箱里没有 {data.get("file")}')
        if not entry['registered']:
            raise ValueError('这段录像还没登记用途，先登记再建运行')
        cycle = next((c for c in entry['cycles'] if c['id'] == data.get('cycle')), None)
        if cycle is None or not cycle.get('videoWindow'):
            raise ValueError('这段录像里没有这一轮的画面')
        deploy = station['deploy']
        run = run_pipeline.create_run(
            store, deploy['recipe']['id'], deploy['recipe']['version'], deploy['binding']['id'],
            deploy['binding']['version'], entry['registered']['sha256'], cycle['videoWindow'][0], cycle['videoWindow'][1],
            station.get('developmentTrust', []), True, registry=registry, configs=configs)
        worker.submit(run['id'])
        return {'id': run['id']}

    @app.put('/api/stations/{station_id}/edge')
    async def save_edge(station_id: str, request: Request):
        data = await body(request)
        station_files.load(station_id, configs)
        saved = edges.set(station_id, data.get('url'))
        return edges.view(station_id) | {'saved': saved}

    @app.post('/api/stations/{station_id}/edge/test')
    async def test_edge(station_id: str, request: Request):
        data = await request.json() if await request.body() else {}
        station_files.load(station_id, configs)
        url = str((data or {}).get('url') or edges.get(station_id) or '').strip()
        return await run_in_threadpool(connections.probe, url, station_id, edge_token)

    @app.delete('/api/stations/{station_id}/edge')
    def clear_edge(station_id: str):
        station_files.load(station_id, configs)
        edges.clear(station_id)
        return edges.view(station_id)

    @app.get('/api/settings/board')
    def board_view():
        return board.view()

    @app.put('/api/settings/board')
    async def save_board(request: Request):
        data = await body(request)
        saved = board.set(data.get('url'))
        return board.view() | {'saved': saved}

    @app.delete('/api/settings/board')
    def clear_board():
        board.clear()
        return board.view()

    @app.post('/api/stations/{station_id}/push')
    async def push_config(station_id: str, request: Request):
        data = await body(request)
        result = await run_in_threadpool(recorded, 'deploy', station_id, data, deploy.push, configs, edges,
                                         station_id, data.get('by'), data.get('note', ''), token=edge_token,
                                         target=data.get('target'), board=board.get())
        if result.get('boardError'):
            reports.append(station_id, 'board', False, data.get('by'), result.get('pushed'),
                           error=result['boardError'], note='看板未下发（Orin 已成功）')
        return result

    def recorded(kind, station_id, data, action, *args, **kwargs):
        try:
            result = action(*args, **kwargs)
        except Exception as error:
            reports.append(station_id, kind, False, data.get('by'), data.get('target') or data.get('weights'),
                           error=f'{type(error).__name__}: {error}', note=data.get('note', ''))
            raise
        reports.append(station_id, kind, True, data.get('by'),
                       result.get('pushed') or result.get('sent'), note=data.get('note', ''))
        return result

    @app.get('/api/workorders')
    async def workorder_list():
        return {'workorders': await run_in_threadpool(workorder_views)}

    def workorder_views():
        rows = []
        for station_id in station_files.list_ids(configs):
            base = (edges or {}).get(station_id)
            row = {'station': station_id, 'edge': bool(base)}
            if base:
                try:
                    row |= workorders.fetch(base, station_id, token=edge_token)
                except ValueError as error:
                    row['error'] = str(error)
            rows.append(row)
        return rows

    @app.post('/api/stations/{station_id}/workorder')
    async def dispatch_workorder(station_id: str, request: Request):
        data = await body(request)
        return await run_in_threadpool(recorded, 'workorder', station_id, data, workorders.dispatch,
                                       configs, edges, station_id, data, token=edge_token)

    @app.post('/api/stations/{station_id}/operator')
    async def set_operator(station_id: str, request: Request):
        data = await body(request)
        return await run_in_threadpool(workorders.operator, station_id, data, edges, token=edge_token)

    @app.get('/api/model-dispatch/candidates')
    def dispatch_candidates():
        return {'models': station_models.candidates(configs, model_root)}

    @app.get('/api/stations/{station_id}/model-conversion')
    async def model_conversion(station_id: str):
        return await run_in_threadpool(station_models.conversion, edges, station_id, token=edge_token)

    @app.get('/api/stations/{station_id}/live')
    async def live_status(station_id: str):
        return await run_in_threadpool(station_control.status, edges, station_id, edge_token)

    @app.post('/api/stations/{station_id}/control')
    async def live_control(station_id: str, request: Request):
        data = await body(request)
        return await run_in_threadpool(station_control.send, edges, station_id, data, token=edge_token)

    @app.post('/api/stations/{station_id}/models')
    async def dispatch_model(station_id: str, request: Request):
        data = await body(request)
        return await run_in_threadpool(recorded, 'model', station_id, data, station_models.dispatch,
                                       model_root, edges, station_id, data, token=edge_token)

    # dispatch history and reports -------------------------------------------
    @app.get('/api/exceptions')
    def exception_list(station: str = None, start: str = None, end: str = None, limit: int = 200):
        events = reports.events(station, None, False, start, end, max(min(limit, 2000), 1))
        return {'total': len(events), 'exceptions': events}

    @app.get('/api/reports/dispatch')
    def dispatch_report(station: str = None, kind: str = None, start: str = None, end: str = None):
        return report_records.summarize(reports.events(station, kind, None, start, end))

    app.mount('/', PageFiles(directory=WEB, html=True), name='page')
    return app


class PageFiles(StaticFiles):
    """Page files are revalidated on every load, so an updated page never runs with a stale cached module."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers['Cache-Control'] = 'no-cache'
        return response



