"""视频流服务的 HTTP 接口：帧服务、工位状态、录像列表与下载。

帧服务（/frame.jpg）供本机检测服务长轮询取画面；录像接口（/recordings）供 PC 拉取样本，
带令牌保护，与检测服务原来的规则一致。写盘、编码、推流都在 service/camera/recorder 里，
本模块只做参数校验与响应组装。
"""
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from video import recorder, stations
from video.paths import ROOT

VERSION_FILE = 'VERSION.json'
MAX_WAIT_S = 5.0


def code_version(root=ROOT):
    """本机视频流服务的发布版本：读 <root>/VERSION.json，没有时返回 {'commit': None}。"""
    path = Path(root) / VERSION_FILE
    if not path.exists():
        return {'commit': None}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return {'commit': None, 'error': f'{VERSION_FILE} 读取失败：{error}'}
    return {key: value for key, value in data.items() if key != 'files'}


def video_router(service, configs, data_root, token=None):
    """装配视频流服务路由：service 供状态与帧，configs 读工位配置，data_root 是 platform_data/stations。"""
    router = APIRouter()

    @router.get('/version')
    def version():
        return code_version()

    @router.get('/stations')
    def station_list():
        return {'stations': service.statuses()}

    @router.get('/stations/{station_id}')
    def station_status(station_id: str):
        return service.status(station_id)

    @router.get('/stations/{station_id}/frame.jpg')
    def frame(station_id: str, after: int = 0, timeout: float = 0.0, width: int = 0):
        """GET .../frame.jpg?after=<帧号>&timeout=<秒>：等帧号更大的最新一帧，返回 JPEG。

        after 传上一帧的帧号即可只拿新画面；timeout 是长轮询等待上限（最多 5 秒）。
        响应头 X-Frame-No / X-Frame-Time / X-Wall-Time 给出帧号与时间基准，检测服务据此推进采样。
        """
        worker = service.worker(station_id)
        got = worker.hub.jpeg(after=max(0, int(after)), timeout=min(max(0.0, float(timeout)), MAX_WAIT_S),
                              width=max(0, int(width)))
        if got is None:
            raise HTTPException(status_code=503, detail='暂无画面（相机未就绪或等待超时）')
        data, number, stream_t, wall = got
        return Response(content=data, media_type='image/jpeg',
                        headers={'X-Frame-No': str(number), 'X-Frame-Time': f'{stream_t:.3f}',
                                 'X-Wall-Time': f'{wall:.3f}', 'Cache-Control': 'no-store'})

    def recording_folder(station_id, request):
        """录像拍的是现场工人：配了令牌就要求 Bearer 令牌（否则 401），再返回该工位的录像目录。"""
        if token and request.headers.get('authorization') != f'Bearer {token}':
            raise HTTPException(status_code=401, detail='录像接口需要有效的访问令牌')
        station = stations.load(station_id, configs)
        return recorder.recording_folder(station, data_root)

    @router.get('/stations/{station_id}/recordings')
    def recordings(station_id: str, request: Request, start: float = None, end: float = None):
        """GET .../recordings?start=&end=：已收尾的录像段（按开始时间升序），供 PC 按轮挑段拉取。"""
        folder = recording_folder(station_id, request)
        found = recorder.list_segments(folder)
        if start is not None:
            found = [s for s in found if s['endWall'] >= start]
        if end is not None:
            found = [s for s in found if s['startWall'] <= end]
        enabled = recorder.recording_settings(stations.load(station_id, configs)) is not None
        return {'station': station_id, 'enabled': enabled, 'segments': found}

    @router.get('/stations/{station_id}/recordings/{name}')
    def recording_file(station_id: str, name: str, request: Request):
        """GET .../recordings/{name}：下载一段录像（.mkv，支持 Range 断点续传）或它的逐帧时间。"""
        folder = recording_folder(station_id, request)
        listed = {n for s in recorder.list_segments(folder) for n in (s['file'], s['frames'])}
        if name not in listed or not (folder / name).exists():
            raise KeyError(name)
        media = 'video/x-matroska' if name.endswith(recorder.VIDEO_SUFFIX) else 'text/csv; charset=utf-8'
        return FileResponse(folder / name, media_type=media, filename=name)

    return router
