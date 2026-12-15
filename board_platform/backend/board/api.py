"""看板显示接口（/api/board/...）：工位、轮记录、统计、总览、实时画面。

轮记录和结果都来自 Orin 上报，看板不判定、不改判、不下发；工位配置与已发布版本由
PC 下发（`POST /api/board/stations/<id>/config`），看板只保存与展示。
"""
import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from board.core import config as core_config
from board.records import cycles, stats
from board.station import deploy, stations

DEFAULT_SOURCES = ('live',)


def parse_sources(value):
    chosen = tuple(s for s in (value or ','.join(DEFAULT_SOURCES)).split(',') if s)
    unknown = [s for s in chosen if s not in cycles.SOURCES]
    if unknown or not chosen:
        raise ValueError(f'sources 只能是 {cycles.SOURCES} 的组合')
    return chosen


def parse_list(value):
    return tuple(s for s in (value or '').split(',') if s)


def board_router(cycle_store, configs=core_config.CONFIG_ROOT, live=None, pc_url=None):
    """Routes over a CycleStore. `live` enables the live routes; `pc_url` is the engineering console link."""
    router = APIRouter(prefix='/api/board')

    def station_view(station_id):
        station = stations.load(station_id, configs)
        view = {**station, 'errors': stations.errors(station, configs)}
        if live is not None:
            view['live'] = live.status(station_id)
        return view

    def merged(station_id, sources):
        stations.load(station_id, configs)
        return cycles.with_result(cycle_store.cycles(station_id, sources))

    @router.get('/config')
    def board_config(request: Request):
        """页面配置：工程端地址只用于右上角跳转和回放链接，不参与下发。"""
        base = pc_url or f'{request.url.scheme}://{request.url.hostname}:8767'
        return {'pcUrl': base}

    @router.get('/stations')
    def list_stations():
        return {'stations': [station_view(s) for s in stations.list_ids(configs)]}

    @router.post('/stations/{station_id}/config')
    async def receive_config(station_id: str, request: Request):
        """接收 PC 下发的工位与已发布版本：看板据此列出工位、显示上线版本。"""
        try:
            data = await request.json()
        except Exception:
            raise ValueError('请求内容不是有效的 JSON')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须是对象')
        received = deploy.receive(station_id, data, configs)
        return {'written': received['written'], 'created': received['created'],
                'station': station_view(station_id)}

    @router.get('/stations/{station_id}')
    def get_station(station_id: str):
        return station_view(station_id)

    @router.get('/stations/{station_id}/cycles')
    def list_cycles(station_id: str, sources: str = None, start: str = None, end: str = None, results: str = None,
                    check: str = None, limit: int = 200, offset: int = 0):
        chosen = stats.select(merged(station_id, parse_sources(sources)), start, end, parse_list(results), check)
        chosen.reverse()
        return {'total': len(chosen), 'cycles': chosen[max(offset, 0):max(offset, 0) + max(min(limit, 2000), 1)]}

    @router.get('/stations/{station_id}/cycles/{cycle_id}')
    def get_cycle(station_id: str, cycle_id: str):
        record = cycle_store.find(station_id, cycle_id)
        return cycles.with_result([record])[0]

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
