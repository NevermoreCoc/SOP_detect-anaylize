"""Board routes (/api/board/...): stations, deployments, cycle records, reviews, statistics and demo data.

Mounted by the platform service on the PC and by the edge service on its own.
Reads cycle records and reviews; the only writes are reviews, deployments,
replay imports and synthetic demo cycles.
"""
import datetime
from pathlib import Path

from fastapi import APIRouter, Request
import asyncio
import json

from fastapi.responses import FileResponse, Response, StreamingResponse

import sop_configs
from prototype_sop.board import cycles, stations, stats, synthetic
from prototype_sop.board.cycles import SOURCES
from prototype_sop.platform_store import read_json

DEFAULT_SOURCES = ('live',)


def parse_sources(value):
    chosen = tuple(s for s in (value or ','.join(DEFAULT_SOURCES)).split(',') if s)
    unknown = [s for s in chosen if s not in SOURCES]
    if unknown or not chosen:
        raise ValueError(f'sources 只能是 {SOURCES} 的组合')
    return chosen


def parse_list(value):
    return tuple(s for s in (value or '').split(',') if s)


def run_judgment(run_store, run):
    """Closed cycle judgment of a finished platform run, rebuilt from its observations and active confirmations."""
    from prototype_sop import run_pipeline
    from prototype_sop.platform_store import read_jsonl
    from prototype_sop.board.judging import closed_judgment, cycle_view
    folder = run_store.run_dir(run['id'])
    manual = [run_pipeline.confirmation_observation(run, r)
              for r in run_pipeline.active_confirmations(run_store.confirmations(run['id']))]
    view = cycle_view(run['recipe'], run['binding'], run_pipeline.atoms(run),
                      read_jsonl(folder / 'observations.jsonl') + manual, run['video']['source'],
                      run['window']['start_s'], run['window']['end_s'], run.get('cycleStartObserved', True))
    return closed_judgment(view)


def record_from_run(store, station, run, judgment, shots=()):
    """A replay cycle record from a finished platform run of this station's binding (one window = one cycle).
    `shots` are the observations the run captured keyframes for."""
    if run['status'] != 'done':
        raise ValueError('运行完成后才能导入为回放轮')
    if run['binding']['id'] != station['deploy']['binding']['id']:
        raise ValueError(f'运行用的工位绑定 {run["binding"]["id"]} 不是工位 {station["id"]} 的绑定')
    if any(r.get('runId') == run['id'] for r in store.cycles(station['id'], ('replay',))):
        raise ValueError('这次运行已经导入过')
    keyframes = {}
    for node in judgment['nodes']:
        shot = next((o for o in node['observations'] if o in shots), None)
        if shot:
            key = f"{node['check']}@{node['target']}" if node.get('target') else node['check']
            keyframes[key] = {'run': run['id'], 'observation': shot}
    started_at = datetime.datetime.fromisoformat(run['createdAt']).astimezone().isoformat(timespec='seconds')
    return cycles.build_record(
        judgment, station=station['id'], source='replay', recipe=run['recipe'], binding=run['binding'],
        started_at=started_at, window=run['window'], end_reason='window_end',
        cycle_id=store.new_id(station['id'], started_at), development_trust=run.get('developmentTrust', []),
        run_id=run['id'], keyframes=keyframes, video_sha=run['video']['sha256'],
        shift=stations.shift_of(station, started_at[11:16]))


def board_router(cycle_store, configs=sop_configs.CONFIG_ROOT, run_store=None, live=None):
    """Routes over a CycleStore. `run_store` (platform runs) enables replay import; `live` the runtime routes."""
    router = APIRouter(prefix='/api/board')

    async def body(request):
        try:
            data = await request.json()
        except Exception:
            raise ValueError('请求内容不是有效的 JSON')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须是对象')
        return data

    def station_view(station_id):
        station = stations.load(station_id, configs)
        deployments = cycle_store.deployments(station_id)
        view = {**station, 'errors': stations.errors(station, configs),
                'lastDeployment': deployments[-1] if deployments else None}
        if live is not None:
            view['live'] = live.status(station_id)
        return view

    def merged(station_id, sources):
        stations.load(station_id, configs)
        return cycles.with_reviews(cycle_store.cycles(station_id, sources), cycle_store.reviews(station_id))

    @router.get('/stations')
    def list_stations():
        return {'stations': [station_view(s) for s in stations.list_ids(configs)]}

    @router.get('/stations/{station_id}')
    def get_station(station_id: str):
        return station_view(station_id)

    @router.put('/stations/{station_id}/deploy')
    async def deploy(station_id: str, request: Request):
        data = await body(request)
        station = stations.load(station_id, configs)
        try:
            target = {k: {'id': str(data[k]['id']), 'version': int(data[k]['version'])} for k in ('recipe', 'binding')}
        except (KeyError, TypeError, ValueError):
            raise ValueError('需要 recipe 与 binding 的 id 和 version')
        if not str(data.get('by') or '').strip():
            raise ValueError('请填写操作人')
        changed = {**station, 'deploy': target}
        problems = stations.errors(changed, configs)
        if problems:
            raise ValueError('；'.join(problems))
        stations.save(changed, configs)
        cycle_store.add_deployment(station_id, 'deploy', target, data['by'].strip(), data.get('note', ''))
        if live is not None:
            live.reload(station_id)
        return station_view(station_id)

    @router.get('/stations/{station_id}/deployments')
    def deployments(station_id: str):
        stations.load(station_id, configs)
        return {'deployments': cycle_store.deployments(station_id)}

    @router.get('/stations/{station_id}/cycles')
    def list_cycles(station_id: str, sources: str = None, start: str = None, end: str = None, results: str = None,
                    check: str = None, limit: int = 200, offset: int = 0):
        chosen = stats.select(merged(station_id, parse_sources(sources)), start, end, parse_list(results), check)
        chosen.reverse()
        return {'total': len(chosen), 'cycles': chosen[max(offset, 0):max(offset, 0) + max(min(limit, 2000), 1)]}

    @router.get('/stations/{station_id}/cycles/{cycle_id}')
    def get_cycle(station_id: str, cycle_id: str):
        record = cycle_store.find(station_id, cycle_id)
        reviews = [r for r in cycle_store.reviews(station_id) if r['cycle'] == cycle_id]
        return {**cycles.with_reviews([record], reviews)[0], 'reviewHistory': reviews}

    @router.post('/stations/{station_id}/cycles/{cycle_id}/reviews')
    async def review(station_id: str, cycle_id: str, request: Request):
        data = await body(request)
        cycle_store.add_review(station_id, cycle_id, data.get('verdict'), data.get('by'), data.get('note', ''),
                               data.get('cause'))
        return get_cycle(station_id, cycle_id)

    @router.post('/stations/{station_id}/reviews/{n}/revoke')
    async def revoke(station_id: str, n: int, request: Request):
        data = await body(request)
        record = cycle_store.revoke_review(station_id, n, data.get('by'), data.get('reason', ''))
        return get_cycle(station_id, record['cycle'])

    @router.get('/stations/{station_id}/summary')
    def summary(station_id: str, sources: str = None, start: str = None, end: str = None, bucket: str = 'day'):
        chosen = stats.select(merged(station_id, parse_sources(sources)), start, end)
        return {'station': station_id, 'sources': parse_sources(sources), 'start': start, 'end': end,
                **stats.summarize(chosen, bucket)}

    @router.get('/overview')
    def overview(sources: str = None, start: str = None, end: str = None):
        rows = []
        for station_id in stations.list_ids(configs):
            chosen = stats.select(merged(station_id, parse_sources(sources)), start, end)
            last = chosen[-1] if chosen else None
            rows.append({'station': station_view(station_id), 'totals': stats.counts(chosen),
                         'cycleDuration': stats.spread([r['durationS'] for r in chosen]),
                         'lastCycle': {k: last[k] for k in ('id', 'startedAt', 'durationS', 'effective')} if last
                         else None})
        return {'stations': rows}

    @router.post('/stations/{station_id}/import-run')
    async def import_run(station_id: str, request: Request):
        if run_store is None:
            raise ValueError('这个服务没有平台运行数据，不能导入')
        data = await body(request)
        station = stations.load(station_id, configs)
        run_id = str(data.get('runId', ''))
        run = run_store.read_run(run_id)
        if run['status'] != 'done':
            raise ValueError('运行完成后才能导入为回放轮')
        shots = {o['id'] for o in read_json(run_store.run_dir(run_id) / 'judgment.json')['observations']
                 if o.get('keyframe')}
        return cycle_store.append(record_from_run(cycle_store, station, run, run_judgment(run_store, run), shots))

    @router.post('/stations/{station_id}/synthetic')
    async def make_synthetic(station_id: str, request: Request):
        data = await body(request)
        station = stations.load(station_id, configs)
        recipe, binding = stations.published(station, configs)
        written = synthetic.generate(cycle_store, station, recipe, binding,
                                     sop_configs.load_library(configs)['atoms'], int(data.get('count', 50)),
                                     int(data.get('seed', 0)),
                                     shift_of=lambda clock: stations.shift_of(station, clock))
        return {'written': len(written)}

    @router.delete('/stations/{station_id}/synthetic')
    def clear_synthetic(station_id: str):
        stations.load(station_id, configs)
        return {'removed': cycle_store.clear_synthetic(station_id)}

    @router.get('/stations/{station_id}/cycles/{cycle_id}/keyframes/{name}')
    def keyframe(station_id: str, cycle_id: str, name: str):
        if not name.endswith('.jpg') or '/' in name or '\\' in name or name.startswith('.'):
            raise ValueError('无效的关键帧名')
        path = Path(cycle_store.keyframe_dir(station_id, cycle_id)) / name
        if not path.exists():
            raise KeyError(name)
        return FileResponse(path, media_type='image/jpeg')

    if live is not None:
        live_routes(router, live, configs)
    return router


def live_routes(router, live, configs):
    @router.get('/stations/{station_id}/live')
    def live_status(station_id: str):
        stations.load(station_id, configs)
        return live.status(station_id)

    @router.post('/stations/{station_id}/live/start')
    async def live_start(station_id: str, request: Request):
        data = await request.json() if await request.body() else {}
        return live.start(station_id, (data or {}).get('by', '看板'))

    @router.post('/stations/{station_id}/live/stop')
    def live_stop(station_id: str):
        return live.stop(station_id)

    @router.post('/stations/{station_id}/cycle')
    async def cycle_action(station_id: str, request: Request):
        data = await request.json()
        return live.request(station_id, (data or {}).get('action'))

    @router.get('/stations/{station_id}/events')
    async def events(station_id: str, request: Request):
        stations.load(station_id, configs)
        hub = live.hub(station_id)
        entry = hub.subscribe()

        async def stream():
            try:
                if hub.last_state:
                    yield sse(hub.last_state)
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(entry[1].get(), timeout=10)
                    except asyncio.TimeoutError:
                        yield ': keepalive\n\n'
                        continue
                    yield sse(event)
            finally:
                hub.unsubscribe(entry)
        return StreamingResponse(stream(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @router.get('/stations/{station_id}/preview.jpg')
    def preview_jpg(station_id: str):
        hub = live.hub(station_id)
        if hub.jpeg is None:
            raise KeyError('还没有实时画面')
        return Response(hub.jpeg, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @router.get('/stations/{station_id}/preview.mjpg')
    async def preview_mjpg(station_id: str, request: Request):
        stations.load(station_id, configs)
        hub = live.hub(station_id)

        async def stream():
            seq = -1
            while not await request.is_disconnected():
                if hub.jpeg is not None and hub.jpeg_seq != seq:
                    seq, data = hub.jpeg_seq, hub.jpeg
                    yield mjpeg_part(data)
                await asyncio.sleep(0.04)
        return StreamingResponse(stream(), media_type='multipart/x-mixed-replace; boundary=frame',
                                 headers={'Cache-Control': 'no-store'})


def sse(event):
    return f'data: {json.dumps(event, ensure_ascii=False)}\n\n'


def mjpeg_part(data):
    return b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(data)).encode() + b'\r\n\r\n' + \
        data + b'\r\n'
