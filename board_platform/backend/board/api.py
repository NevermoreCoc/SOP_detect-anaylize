"""看板显示接口（/api/board/...）：工位、轮记录、统计、总览、实时画面。

轮记录和结果都来自 Orin 上报，看板不判定、不改判、不下发。工位配置与已发布版本由
PC 下发（`POST /api/board/stations/<id>/config`）；看板可以先登记工位（`POST /api/board/stations`）、
分配工位屏显示哪些工步（`/layout`），两者都只存本机。
"""
import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from board.core import config as core_config
from board.records import cycles, stats
from board.station import deploy, display, layout, setup, stations

DEFAULT_SOURCES = ('live',)


def parse_sources(value):
    chosen = tuple(s for s in (value or ','.join(DEFAULT_SOURCES)).split(',') if s)
    unknown = [s for s in chosen if s not in cycles.SOURCES]
    if unknown or not chosen:
        raise ValueError(f'sources 只能是 {cycles.SOURCES} 的组合')
    return chosen


def parse_list(value):
    return tuple(s for s in (value or '').split(',') if s)


async def body_of(request):
    try:
        data = await request.json()
    except Exception:
        raise ValueError('请求内容不是有效的 JSON')
    if not isinstance(data, dict):
        raise ValueError('请求内容必须是对象')
    return data


def board_router(cycle_store, configs=core_config.CONFIG_ROOT, live=None, pc_url=None, local_video=None,
                 video_store=None, playback=None):
    """Routes over a CycleStore. `live` enables the live routes; `pc_url` is the engineering console link;
    `local_video` provides fallback video from the pushed source when Orin is unavailable;
    `video_store` keeps recordings uploaded by PC for independent board playback;
    `playback` is the recording playback clock shared with Orin."""
    router = APIRouter(prefix='/api/board')
    if video_store is None:
        from board.station.videos import VideoStore
        video_store = VideoStore(Path(configs).parent / 'platform_data')
    if playback is None:
        from board.station.playback import PlaybackStore
        playback = PlaybackStore(configs, Path(configs).parent / 'platform_data')

    def station_view(station_id):
        station = stations.load(station_id, configs)
        kind = (station.get('source') or {}).get('kind')
        view = {**station, 'videoKind': 'replay' if kind == 'file' else 'live',
                'errors': stations.errors(station, configs),
                'display': display.load(cycle_store.station_dir(station_id))}
        try:
            recipe, binding = stations.published(station, configs)
            view['steps'] = stations.recipe_steps(recipe)
            view['targetNames'] = binding.get('targetNames') or {}
        except (KeyError, TypeError, ValueError):
            view['steps'], view['targetNames'] = [], {}
        view['layout'] = layout.load(cycle_store.station_dir(station_id), view['steps'])
        view['registered'] = setup.registered(station)     # 只在看板登记过，PC 还没下发
        if live is not None:
            status = live.status(station_id)
            flags = attachment_flags(live, station_id, station, status, video_store)
            view['live'] = {**status, **flags,
                            'attached': flags['attachedReplay'] if kind == 'file' else flags['attachedLive']}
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

    @router.get('/setup-options')
    def setup_options():
        return setup.options(video_store.list(), configs)

    @router.post('/stations')
    async def create_station(request: Request):
        """登记新工位：只写看板本机，不下发 Orin。"""
        return station_view(setup.create(await body_of(request), configs)['id'])

    @router.post('/stations/{station_id}/setup')
    async def update_station(station_id: str, request: Request):
        setup.update(station_id, await body_of(request), configs)
        return station_view(station_id)

    @router.delete('/stations/{station_id}')
    def remove_station(station_id: str):
        """删除登记错的工位；已有轮记录或由 PC 下发的不能删。"""
        stations.load(station_id, configs)
        folder = cycle_store.station_dir(station_id)
        if cycle_store.cycles(station_id, cycles.SOURCES):
            raise ValueError('这个工位已有轮记录，不能删除')
        setup.remove(station_id, configs)
        if local_video is not None:
            local_video.ensure(station_id, {}, False)     # 停掉正在放的本机录像
        for path in (layout.path_of(folder), display.path_of(folder)):
            path.unlink(missing_ok=True)
        return {'removed': station_id}

    @router.post('/stations/{station_id}/layout')
    async def update_layout(station_id: str, request: Request):
        """保存工位屏的工步分配；`{reset: true}` 恢复按工序卡片分组。"""
        view, data = station_view(station_id), await body_of(request)
        folder = cycle_store.station_dir(station_id)
        return layout.reset(folder, view['steps']) if data.get('reset') is True \
            else layout.save(folder, data, view['steps'])

    @router.post('/stations/{station_id}/config')
    async def receive_config(station_id: str, request: Request):
        """接收 PC 下发的工位与已发布版本：看板据此列出工位、显示上线版本。"""
        data = await body_of(request)
        received = deploy.receive(station_id, data, configs)
        return {'written': received['written'], 'created': received['created'],
                'station': station_view(station_id)}

    @router.get('/stations/{station_id}')
    def get_station(station_id: str):
        return station_view(station_id)

    @router.post('/stations/{station_id}/display')
    async def update_display(station_id: str, request: Request):
        """保存看板本机显示偏好（画面旋转角度）；不向 Orin 下发，也不改工位配置。"""
        stations.load(station_id, configs)
        data = await body_of(request)
        return display.save(cycle_store.station_dir(station_id), data.get('rotation'))

    @router.get('/stations/{station_id}/playback')
    def get_playback(station_id: str):
        """当前回放进度；Orin 识别启动和快进时轮询这里对齐录像位置。"""
        station = stations.load(station_id, configs)
        return playback.state(station_id, station)

    @router.post('/stations/{station_id}/playback')
    async def update_playback(station_id: str, request: Request):
        """录像回放控制：fastForward（快进若干秒）/ seek（跳到指定秒）/ restart（从头播放）。"""
        station = stations.load(station_id, configs)
        data = await body_of(request)
        action = data.get('action', 'fastForward')
        if action == 'fastForward':
            return playback.seek(station_id, station, delta=float(data.get('seconds', 30)))
        if action == 'seek':
            return playback.seek(station_id, station, position=float(data.get('positionS', 0)))
        if action == 'restart':
            return playback.seek(station_id, station, position=0.0)
        raise ValueError('action 只能是 fastForward / seek / restart 之一')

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
        result = stats.summarize(chosen, bucket)
        return {'station': station_id, 'sources': parse_sources(sources), 'start': start, 'end': end,
                **result, 'trend': stats.fill(result['trend'], bucket, start, end)}

    @router.get('/overview')
    def overview(sources: str = None, start: str = None, end: str = None, bucket: str = 'day', recent: int = 12):
        """各工位一行，加上所选时段的合计：趋势、不合格步骤排行、问题分布、最近的轮。"""
        rows, everything, ranking = [], [], []
        for station_id in stations.list_ids(configs):
            chosen = stats.select(merged(station_id, parse_sources(sources)), start, end)
            last = chosen[-1] if chosen else None
            view = station_view(station_id)
            summary = stats.summarize(chosen, bucket)
            everything += [{**r, 'stationName': view['name']} for r in chosen]
            ranking += [{**s, 'station': station_id, 'stationName': view['name']} for s in summary['stepRanking']
                        if s['failed'] or s['uncertain']]
            rows.append({'station': view, 'trend': stats.fill(summary['trend'], bucket, start, end),
                         'recent': [{'id': r['id'], 'effective': r['effective'], 'durationS': r['durationS'],
                                     'startedAt': r['startedAt']} for r in chosen[-max(recent, 0):]],
                         'totals': stats.counts(chosen),
                         'cycleDuration': stats.spread([r['durationS'] for r in chosen]),
                         'lastCycle': {k: last[k] for k in ('id', 'startedAt', 'durationS', 'effective')} if last
                         else None})
        everything.sort(key=lambda r: stats.parse_time(r['startedAt']))
        total = stats.summarize(everything, bucket)
        ranking.sort(key=lambda s: (-s['failed'], -s['uncertain'], s['station'], s['key']))
        latest = [{k: r.get(k) for k in ('id', 'station', 'stationName', 'startedAt', 'durationS', 'effective',
                                         'endReason', 'source')}
                  | {'problems': [s['name'] for s in r['steps'] if s['outcome'] in ('failed', 'uncertain')]}
                  for r in reversed(everything[-max(recent, 0):] if recent > 0 else [])]
        return {'stations': rows, 'bucket': bucket, 'totals': total['totals'],
                'trend': stats.fill(total['trend'], bucket, start, end), 'stepRanking': ranking,
                'issueTypes': total['issueTypes'], 'endReasons': total['endReasons'], 'recent': latest}

    @router.get('/stations/{station_id}/cycles/{cycle_id}/keyframes/{name}')
    def keyframe(station_id: str, cycle_id: str, name: str):
        if not name.endswith('.jpg') or '/' in name or '\\' in name or name.startswith('.'):
            raise ValueError('无效的关键帧名')
        path = Path(cycle_store.keyframe_dir(station_id, cycle_id)) / name
        if not path.exists():
            raise KeyError(name)
        return FileResponse(path, media_type='image/jpeg')

    @router.head('/videos/{sha}')
    def has_video(sha: str):
        return Response(status_code=200 if video_store.has(sha) else 404)

    @router.post('/videos/{sha}')
    async def upload_video(sha: str, request: Request):
        """PC 下发离线录像时上传到这里；看板本机独立播放，不依赖 PC / Orin 在线。"""
        path = video_store.path(sha)
        if video_store.has(sha):
            return {'sha': video_store.safe_sha(sha), 'exists': True}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.video.tmp')
        size = 0
        try:
            with open(tmp, 'wb') as handle:
                async for chunk in request.stream():
                    if chunk:
                        handle.write(chunk)
                        size += len(chunk)
            if size <= 0:
                raise ValueError('录像文件为空')
            tmp.replace(path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return {'sha': video_store.safe_sha(sha), 'bytes': size}

    if live is not None:
        live_routes(router, live, configs, local_video, pc_url, playback, video_store)
    return router


def edge_playing(status):
    """Orin 正常上报且识别运行时（含加载模型阶段）才用 Orin 画面；其余情况用本地源兜底。

    加载模型阶段 Orin 已先打开视频源并推原始预览，看板可以先显示画面（状态仍是“未识别”），
    等模型就绪进入 running 后同一路预览带上检测框，避免“先看视频、后起识别”时画面中断。
    """
    return status.get('connection') == 'connected' and status.get('state') in ('loading', 'running')


def video_kind_of(station):
    return 'replay' if (station.get('source') or {}).get('kind') == 'file' else 'live'


def replay_file_available(station, video_store):
    source = station.get('source') or {}
    if source.get('kind') != 'file':
        return False
    sha = source.get('video')
    if sha and video_store.has(sha):
        return True
    local = source.get('videoPath')
    if local and Path(local).is_file():
        return True
    safe = ''.join(c for c in str(sha or '') if c in '0123456789abcdefABCDEF')[:64] or 'video'
    cache = Path(video_store.root).parent / 'sources' / f'{safe}.video'
    return cache.is_file() and cache.stat().st_size > 0


def edge_matches_source(station, status):
    """Orin 正在放的录像是否就是看板当前选中的那段；实时相机源不限制。"""
    source = station.get('source') or {}
    if source.get('kind') != 'file':
        return True
    remote = status.get('source')
    if not isinstance(remote, dict):
        return True
    if remote.get('kind') != 'file':
        return False
    if remote.get('video'):
        return remote.get('video') == source.get('video')
    # 旧版 Orin 状态里没有指纹，只能按文件名比对；不同录像不会误用 Orin 画面
    local = source.get('videoPath') or ''
    return bool(remote.get('path')) and Path(local).name == remote.get('path')


def attachment_flags(live, station_id, station, status, video_store):
    """实时接入=Orin 视频流服务(video_serve)或实时识别预览在线；回放接入=本机有录像或 Orin 在放录像。"""
    record = status.get('recordSource')
    standby = False
    checker = getattr(live, 'video_fresh', None)
    if checker:
        standby = bool(checker(station_id))
    edge = edge_playing(status)
    matched = edge and edge_matches_source(station, status)
    attached_live = standby or (matched and (not record or record == 'live'))
    attached_replay = (matched and (not record or record == 'replay')) or replay_file_available(station, video_store)
    return {'attachedLive': attached_live, 'attachedReplay': attached_replay}


def live_routes(router, live, configs, local_video=None, pc_url=None, playback=None, video_store=None):
    def console_url(request):
        return pc_url or f'{request.url.scheme}://{request.url.hostname}:8767'

    def stop_local(station_id, station):
        if local_video is not None:
            local_video.ensure(station_id, station, False)

    def standby_fresh(station_id):
        checker = getattr(live, 'video_fresh', None)
        return bool(checker and checker(station_id))

    def preview_fresh(station_id):
        checker = getattr(live, 'preview_fresh', None)
        return True if not callable(checker) else bool(checker(station_id))

    def desired_kind(station, request):
        """看板当前查看的数据源（实时/录像回放）优先；未指定时按工位自身视频源。"""
        mode = request.query_params.get('mode')
        return mode if mode in ('live', 'replay') else video_kind_of(station)

    def edge_ready(station_id, station, status, kind):
        """运行中且已收到新鲜预览帧；Orin 录像源类型/录像指纹要和当前查看一致，避免显示旧录像。"""
        if not edge_playing(status):
            return False
        record = status.get('recordSource')
        if record and record != kind:
            return False
        if not edge_matches_source(station, status):
            return False
        return preview_fresh(station_id) and live.hub(station_id).jpeg is not None

    def video_info(station_id, station, status, request):
        kind = desired_kind(station, request)
        if edge_ready(station_id, station, status, kind):
            stop_local(station_id, station)
            return {'mode': 'edge', 'available': True}
        if kind == 'live' and standby_fresh(station_id):
            stop_local(station_id, station)
            return {'mode': 'edge-standby', 'available': True}
        # 实时画面只来自 Orin 视频流服务或识别预览；只有录像回放才用看板本机录像
        if kind == 'replay' and video_kind_of(station) == 'replay' and local_video is not None:
            return local_video.ensure(station_id, station, True, pc_url=console_url(request))
        stop_local(station_id, station)
        return {'mode': 'none', 'available': False}

    @router.get('/stations/{station_id}/live')
    def live_status(station_id: str, request: Request):
        station = stations.load(station_id, configs)
        status = live.status(station_id)
        kind = desired_kind(station, request)
        flags = attachment_flags(live, station_id, station, status, video_store)
        result = {**status, **flags,
                  'attached': flags['attachedReplay'] if kind == 'replay' else flags['attachedLive'],
                  'video': video_info(station_id, station, status, request), 'videoKind': kind,
                  'liveKeyframes': live.live_keyframes(station_id)}
        if playback is not None:
            result['playback'] = playback.state(station_id, station)
        return result

    @router.get('/stations/{station_id}/live/keyframes/{cycle}/{name}')
    def live_keyframe(station_id: str, cycle: str, name: str):
        """当前一轮刚完成的步骤的关键帧；换轮后旧图即不可取，历史图看轮记录。"""
        stations.load(station_id, configs)
        return Response(live.live_keyframe(station_id, cycle, name), media_type='image/jpeg',
                        headers={'Cache-Control': 'private, max-age=3600'})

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
    def preview_jpg(station_id: str, request: Request):
        station = stations.load(station_id, configs)
        hub = live.hub(station_id)
        status = live.status(station_id)
        kind = desired_kind(station, request)
        if edge_ready(station_id, station, status, kind) and hub.jpeg is not None:
            data = hub.jpeg
        elif kind == 'live' and standby_fresh(station_id):
            data, _ = live.video_frame(station_id)
        elif kind == 'replay' and video_kind_of(station) == 'replay' and local_video is not None:
            local_video.ensure(station_id, station, True, pc_url=console_url(request))
            data, _ = local_video.frame(station_id)
        else:
            data = None
        if data is None:
            return Response(status_code=404)
        return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @router.get('/stations/{station_id}/preview.mjpg')
    async def preview_mjpg(station_id: str, request: Request):
        hub = live.hub(station_id)
        base = console_url(request)

        async def stream():
            edge_seq, standby_seq, local_seq = -1, -1, -1
            while not await request.is_disconnected():
                # 每轮重读工位配置：长连接的 MJPEG 必须跟随 PC 下发的新录像源，
                # 不能拿连接建立时的旧 source 反复 ensure，把本地播放拉回旧录像。
                try:
                    station = stations.load(station_id, configs)
                except (KeyError, ValueError):
                    break
                kind = desired_kind(station, request)
                station_kind = video_kind_of(station)
                status = live.status(station_id)
                if edge_ready(station_id, station, status, kind):
                    stop_local(station_id, station)
                    if hub.jpeg is not None and hub.jpeg_seq != edge_seq:
                        edge_seq, data = hub.jpeg_seq, hub.jpeg
                        yield mjpeg_part(data)
                elif kind == 'live' and standby_fresh(station_id):
                    stop_local(station_id, station)
                    data, current = live.video_frame(station_id)
                    if data is not None and current != standby_seq:
                        standby_seq = current
                        yield mjpeg_part(data)
                elif kind == 'replay' and station_kind == 'replay' and local_video is not None:
                    local_video.ensure(station_id, station, True, pc_url=base)
                    data, current = local_video.frame(station_id)
                    if data is not None and current != local_seq:
                        local_seq = current
                        yield mjpeg_part(data)
                else:
                    stop_local(station_id, station)
                await asyncio.sleep(0.04)
        return StreamingResponse(stream(), media_type='multipart/x-mixed-replace; boundary=frame',
                                 headers={'Cache-Control': 'no-store'})


def sse(event):
    return f'data: {json.dumps(event, ensure_ascii=False)}\n\n'


def mjpeg_part(data):
    return b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(data)).encode() + b'\r\n\r\n' + \
        data + b'\r\n'
