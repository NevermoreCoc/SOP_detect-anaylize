"""Edge service (运营端): live station runtimes and the board, without the engineering console.

Runs on the edge box (AGX Orin) next to the cameras; the engineering console
stays on the PC and published configs are synced here (git pull or copy of
prototype_sop/recipes, bindings, stations and the atom library).

    python -m prototype_sop.board.serve --host 0.0.0.0 --port 8780 --autostart station40
"""
import argparse
import sys
from contextlib import asynccontextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse  # noqa: E402

import sop_configs  # noqa: E402
import video_registry  # noqa: E402
from project_config import ROOT  # noqa: E402
from prototype_sop.board.api import board_router  # noqa: E402
from prototype_sop.board.cycles import CycleStore  # noqa: E402
from prototype_sop.board.live import LiveManager  # noqa: E402
from prototype_sop.platform_store import DATA  # noqa: E402

PAGE_DIR = HERE.parent
PAGE_FILES = ('board.html', 'board.bundle.js', 'board.css')


def create_edge_app(data=DATA, configs=sop_configs.CONFIG_ROOT, registry=video_registry.REGISTRY, root=ROOT,
                    autostart=(), live=None):
    cycle_store = CycleStore(Path(data) / 'stations')
    live = live or LiveManager(cycle_store, configs, Path(data) / 'stations', registry, root,
                               lambda: sop_configs.load_library(configs)['atoms'])

    @asynccontextmanager
    async def lifespan(app):
        for station_id in autostart:
            try:
                live.start(station_id, 'autostart')
            except (KeyError, ValueError) as error:   # shown on the board; other stations still start
                print(f'工位 {station_id} 未能启动：{error}', flush=True)
        yield
        live.stop_all()

    app = FastAPI(title='SOP运营端', lifespan=lifespan)
    app.state.live, app.state.cycle_store = live, cycle_store

    @app.exception_handler(ValueError)
    async def bad_request(request, error):
        return JSONResponse({'error': str(error)}, status_code=400)

    @app.exception_handler(KeyError)
    async def not_found(request, error):
        return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

    app.include_router(board_router(cycle_store, Path(configs), live=live))

    @app.get('/')
    def home():
        return RedirectResponse('/board.html')

    @app.get('/{name}')
    def page(name: str):
        if name not in PAGE_FILES or not (PAGE_DIR / name).exists():
            return JSONResponse({'error': '找不到'}, status_code=404)
        return FileResponse(PAGE_DIR / name, headers={'Cache-Control': 'no-cache'})

    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--host', default='127.0.0.1', help='监听地址；产线局域网访问用 0.0.0.0')
    parser.add_argument('--port', type=int, default=8780)
    parser.add_argument('--data', type=Path, default=DATA, help='运营数据目录（默认 platform_data/）')
    parser.add_argument('--configs', type=Path, default=sop_configs.CONFIG_ROOT, help='已发布配置的根目录')
    parser.add_argument('--autostart', nargs='*', default=[], help='启动时开始实时识别的工位')
    args = parser.parse_args()
    print(f'SOP 运营端：http://{args.host}:{args.port}/board.html', flush=True)
    uvicorn.run(create_edge_app(args.data, args.configs, autostart=args.autostart), host=args.host, port=args.port,
                log_level='warning')


if __name__ == '__main__':
    main()
