"""SOP Orin 视频流服务：应用装配。

进程入口是仓库根目录的 serve.py。本文件只做装配：生命周期里起停 VideoService、
把 ValueError / KeyError 映射成 400 / 404、挂上路由；相机取流在 video/camera.py，
录像在 video/recorder.py，帧服务与推流在 video/frames.py 与 video/service.py。
"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from video.api import video_router
from video.service import VideoService
from video.settings import SETTINGS

log = logging.getLogger('video.main')


def _configure_logging():
    """服务进程的日志出口：级别取环境变量 VIDEO_LOG_LEVEL（默认 INFO），格式带时间与模块名。"""
    import os
    logging.basicConfig(level=os.environ.get('VIDEO_LOG_LEVEL', 'INFO').upper(),
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')


def create_app(configs, data_root, board_url=None, token=None, settings=None, service=None):
    """装配并返回 FastAPI 应用。

    参数：configs 已发布配置根目录（检测服务同一份）；data_root 运营数据根目录
    （platform_data，录像默认在 <data_root>/stations/<工位>/recordings）；board_url 看板地址，
    为空则不推原始画面；token 录像接口令牌；settings 进程参数；service 可注入替身（测试用）。
    """
    settings = settings or SETTINGS
    data_root = Path(data_root)
    service = service or VideoService(Path(configs), data_root / 'stations', board_url, token, settings)

    @asynccontextmanager
    async def lifespan(app):
        service.start()
        yield
        service.stop()

    app = FastAPI(title='SOP Orin 视频流服务', lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(ValueError)
    async def bad_request(request, error):
        log.warning('请求被拒绝 %s %s：%s', request.method, request.url.path, error)
        return JSONResponse({'error': str(error)}, status_code=400)

    @app.exception_handler(KeyError)
    async def not_found(request, error):
        log.warning('找不到资源 %s %s：%s', request.method, request.url.path, error)
        return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

    app.include_router(video_router(service, Path(configs), data_root / 'stations', token), prefix='/api/video')
    return app
