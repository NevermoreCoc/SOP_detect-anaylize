"""接收 Orin 上报的接口（/api/edge/...）；所有结果均为边缘内核输出，这里不重新判定。"""
import hmac
import json

from fastapi import APIRouter, HTTPException, Request

from board.reporting.receiver import MAX_JPEG_BYTES

MAX_JSON_BYTES = 10 * 1024 * 1024


def edge_router(receiver, token=None):
    router = APIRouter(prefix='/api/edge')

    def authorize(request):
        if token:
            supplied = request.headers.get('Authorization', '')
            expected = f'Bearer {token}'
            if not hmac.compare_digest(supplied, expected):
                raise HTTPException(401, 'Orin 接入令牌无效')

    async def json_body(request):
        authorize(request)
        if int(request.headers.get('Content-Length') or 0) > MAX_JSON_BYTES:
            raise HTTPException(413, 'JSON 内容过大')
        raw = await request.body()
        if len(raw) > MAX_JSON_BYTES:
            raise HTTPException(413, 'JSON 内容过大')
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError('请求内容不是有效的 JSON')
        if not isinstance(data, dict):
            raise ValueError('请求内容必须是对象')
        return data

    async def jpeg_body(request):
        authorize(request)
        if not request.headers.get('Content-Type', '').startswith('image/jpeg'):
            raise HTTPException(415, '内容必须是 image/jpeg')
        if int(request.headers.get('Content-Length') or 0) > MAX_JPEG_BYTES:
            raise HTTPException(413, 'JPEG 内容过大')
        return await request.body()

    @router.post('/stations/{station_id}/status')
    async def status(station_id: str, request: Request):
        return receiver.ingest_status(station_id, await json_body(request))

    @router.post('/stations/{station_id}/events')
    async def events(station_id: str, request: Request):
        return receiver.ingest_event(station_id, await json_body(request))

    @router.post('/stations/{station_id}/preview.jpg')
    async def preview(station_id: str, request: Request):
        return receiver.ingest_preview(station_id, await jpeg_body(request))

    @router.post('/stations/{station_id}/video.jpg')
    async def video(station_id: str, request: Request):
        return receiver.ingest_video(station_id, await jpeg_body(request))

    @router.post('/stations/{station_id}/cycles/{cycle_id}')
    async def cycle(station_id: str, cycle_id: str, request: Request):
        return receiver.ingest_cycle(station_id, cycle_id, await json_body(request))

    @router.post('/stations/{station_id}/cycles/{cycle_id}/keyframes/{name}')
    async def keyframe(station_id: str, cycle_id: str, name: str, request: Request):
        return receiver.ingest_keyframe(station_id, cycle_id, name, await jpeg_body(request))

    @router.post('/stations/{station_id}/live/{cycle}/keyframes/{name}')
    async def live_keyframe(station_id: str, cycle: str, name: str, request: Request):
        data = await jpeg_body(request)
        return receiver.ingest_live_keyframe(station_id, cycle, name, request.query_params.get('t'), data)

    return router
