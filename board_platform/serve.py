"""SOP 运营看板：显示 Orin 上报的实时画面、工序状态、报警与统计。

看板只做展示（设计.md 4.3、6.3）：拉 Orin 推来的 MJPEG 画面和结构化结果，落盘轮记录、
汇总合规与节拍。判定在 Orin 的 `edge/judging/kernel.py` 完成，看板不判定、不出配置、不下发。

    python serve.py --host 0.0.0.0 --port 8766

也可在 Python 内用 uvicorn.run 启动（等价于上面的命令行）：

    import uvicorn
    from serve import create_app
    uvicorn.run(create_app(), host='0.0.0.0', port=8766, log_level='warning', timeout_graceful_shutdown=3)
"""
import argparse
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE / 'frontend'
sys.path.insert(0, str(HERE / 'backend'))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from board.api import board_router  # noqa: E402
from board.core import config as core_config  # noqa: E402
from board.records.cycles import CycleStore  # noqa: E402
from board.reporting.api import edge_router  # noqa: E402
from board.reporting.local_video import LocalVideo  # noqa: E402
from board.reporting.receiver import EdgeReceiver  # noqa: E402
from board.station.playback import PlaybackStore  # noqa: E402
from board.station.videos import VideoStore  # noqa: E402
from board.storage import DATA  # noqa: E402


def create_app(cycle_store=None, configs=core_config.CONFIG_ROOT, live=None, edge_token=None, pc_url=None,
               data=DATA, local_video=None):
    cycle_store = cycle_store or CycleStore(Path(data) / 'stations')
    edge_token = os.environ.get('SOP_EDGE_TOKEN') if edge_token is None else edge_token
    live = live or EdgeReceiver(cycle_store, configs)
    pc_url = os.environ.get('SOP_PC_URL') if pc_url is None else pc_url
    playback = PlaybackStore(Path(configs), Path(data))
    local_video = local_video or LocalVideo(Path(configs), Path(data), pc_url, playback=playback)
    video_store = VideoStore(Path(data))

    @asynccontextmanager
    async def lifespan(app):
        yield
        live.stop_all()
        local_video.stop_all()

    app = FastAPI(title='SOP看板', lifespan=lifespan)

    @app.exception_handler(ValueError)
    async def bad_request(request: Request, error):
        return JSONResponse({'error': str(error)}, status_code=400)

    @app.exception_handler(KeyError)
    async def not_found(request: Request, error):
        return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

    app.include_router(board_router(cycle_store, Path(configs), live=live, pc_url=pc_url,
                                    local_video=local_video, video_store=video_store, playback=playback))
    app.include_router(edge_router(live, token=edge_token))

    @app.get('/')
    def page():
        return FileResponse(WEB / 'board.html', headers={'Cache-Control': 'no-cache'})

    app.mount('/', PageFiles(directory=WEB, html=True), name='page')
    return app


class PageFiles(StaticFiles):
    """Page files are revalidated on every load, so an updated page never runs with a stale cached module."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers['Cache-Control'] = 'no-cache'
        return response


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--host', default='0.0.0.0', help='监听地址；需要接收 Orin 上报时用 0.0.0.0')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--configs', type=Path, help='已发布配置的根目录（默认 config/）')
    parser.add_argument('--data', type=Path, default=DATA, help='看板数据目录（默认 platform_data/）')
    parser.add_argument('--pc-url', default=None,
                        help='PC 工程端地址，仅用于“工程端”跳转和回放链接（默认按访问地址推导 :8767）')
    args = parser.parse_args()
    print(f'SOP 看板：http://{args.host}:{args.port}/', flush=True)
    app = create_app(configs=args.configs or core_config.CONFIG_ROOT, pc_url=args.pc_url, data=args.data)
    # SSE / MJPEG 是无限长连接，优雅关闭最多等 3 秒后强制收尾，避免 Ctrl+C 停不下来
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning', timeout_graceful_shutdown=3)


if __name__ == '__main__':
    main()
