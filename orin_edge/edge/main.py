"""Orin 工位端服务装配：FastAPI 应用与命令行入口。

采集、推理与判定都在本机完成，断网照常运行。PC 通过 REST 下发工艺、工单与模型
（/api/edge/...），看板通过 MJPEG、SSE 与 WebSocket 订阅结果。本文件只做装配：
在生命周期里起停上报与工位、把 ValueError / KeyError 映射成 400 / 404、挂上路由；
判定在 edge/core/kernel.py，路由实现在 edge/api.py，看板页面与统计不在本仓库。

从仓库根目录运行 `python serve.py`（薄封装），或 `python -m edge.main`。
"""
import argparse
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

import edge.core.config
import edge.core.run.videos
from edge.api import edge_router
from edge.core.paths import ROOT
from edge.records.cycles import CycleStore
from edge.reporting.uplink import EdgeUplink
from edge.runtime.live import LiveManager
from edge.settings import SETTINGS
from edge.station import stations
from edge.storage import DATA

log = logging.getLogger('edge.main')


def _configure_logging():
    """服务进程的日志出口：级别取环境变量 EDGE_LOG_LEVEL（默认 INFO），格式带时间与模块名。

    只配一次根 logger；uvicorn 自己的日志器由 uvicorn.run 的 log_level 控制，互不覆盖。
    参数 / 配置错误由异常处理器统一记 warning，PC 下发出错时在 journalctl 里能直接看到原因。
    """
    logging.basicConfig(level=os.environ.get('EDGE_LOG_LEVEL', 'INFO').upper(),
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')


def create_edge_app(data=DATA, configs=edge.core.config.CONFIG_ROOT, registry=edge.core.run.videos.REGISTRY, root=ROOT,
                    autostart=(), live=None, board_url=None, token=None, uplink=None, settings=None):
    """装配并返回 FastAPI 应用，测试与 uvicorn 都走这里。

    data / configs / registry / root 分别是运营数据目录、已发布配置根目录、录像登记与
    仓库根；autostart 是启动时自动开始实时识别的工位 id（仅在该工位没有持久化运行记录
    时作为回退，平台启停 / 暂停过的工位以落盘的 runtime.json 为准）；board_url 与 token
    用来构造向看板上报的 EdgeUplink（board_url 为空则不上报）。live、uplink、settings
    传入时复用外部实例（测试注入用），不传则就地新建。

    返回 FastAPI 实例。函数本身不抛异常：autostart 里工位启动失败
    （KeyError 工位不存在 / ValueError 配置有问题）只在 lifespan 内打印，不牵连其他工位。
    """
    settings = settings or SETTINGS   # 缺省用进程级参数，即 config/settings.json + DEFAULTS
    cycle_store = CycleStore(Path(data) / 'stations')
    live = live or LiveManager(cycle_store, configs, Path(data) / 'stations', registry, root,
                               lambda: edge.core.config.load_library(configs)['atoms'], app_settings=settings)
    token = os.environ.get('SOP_EDGE_TOKEN') if token is None else token
    uplink = uplink or (EdgeUplink(board_url, cycle_store, token, settings=settings) if board_url else None)
    if uplink:
        # 每个工位挂上自己的事件总线与状态快照，看板断线重连后能立刻拿到当前状态
        for station_id in stations.list_ids(configs):
            uplink.attach(station_id, live.hub(station_id), lambda sid=station_id: live.status(sid))

    @asynccontextmanager
    async def lifespan(app):
        # 顺序有讲究：先起上报再起工位，避免最初的几个事件丢掉；收尾反过来，
        # 先把工位全停掉再关上报，保证最后一条轮记录还有机会送出
        if uplink:
            uplink.start()
        # 先恢复上次的运行状态（持久化优先，没记录的工位退回 autostart 默认项），
        # 这样 Orin 或看板服务重启恢复后，看板进来看到的还是操作员上次配置的启停 / 暂停态
        live.restore(autostart)
        yield
        live.stop_all()
        if uplink:
            uplink.close()

    app = FastAPI(title='SOP Orin 工位端', lifespan=lifespan)
    app.state.live, app.state.cycle_store, app.state.uplink = live, cycle_store, uplink

    # 统一约定：业务层用 ValueError 表示参数/配置不合法、KeyError 表示找不到资源，
    # 在这里一次性映射成 400 / 404，各路由就不用逐个 try
    @app.exception_handler(ValueError)
    async def bad_request(request, error):
        log.warning('请求被拒绝 %s %s：%s', request.method, request.url.path, error)
        return JSONResponse({'error': str(error)}, status_code=400)

    @app.exception_handler(KeyError)
    async def not_found(request, error):
        # KeyError 的 str() 自带引号，这里统一中文化成“找不到：xxx”
        log.warning('找不到资源 %s %s：%s', request.method, request.url.path, error)
        return JSONResponse({'error': f'找不到：{error}'}, status_code=404)

    app.include_router(edge_router(cycle_store, Path(configs), live=live))
    return app


def server_options(options, defaults=None, env=None):
    """合成最终启动参数：命令行 > 环境变量 BOARD_PLATFORM_URL（仅看板地址）> config/settings.json > 内置默认值。

    options 是 argparse 结果，未在命令行给出的项为 None；defaults 缺省用进程参数里的
    server 分组；env 缺省用 os.environ（测试可注入）。data / configs 的相对路径按仓库根解析。
    返回 {'host','port','data','configs','autostart','board_url'}；端口越界抛 ValueError。
    """
    defaults = (defaults or SETTINGS)['server']
    env = os.environ if env is None else env
    host = options.host or defaults['host']
    port = int(options.port or defaults['port'])
    if not 0 < port < 65536:
        raise ValueError(f'端口必须在 1~65535 之间：{port}')

    def folder(value):
        path = Path(value)
        return path if path.is_absolute() else ROOT / path

    return {
        'host': host,
        'port': port,
        'data': folder(options.data) if options.data else folder(defaults['data']),
        'configs': folder(options.configs) if options.configs else folder(defaults['configs']),
        'autostart': list(defaults['autostart']) if options.autostart is None else list(options.autostart),
        'board_url': options.board_url or env.get('BOARD_PLATFORM_URL') or defaults['boardUrl'],
    }


def main():
    """命令行入口：解析参数、打印监听与上报地址，然后阻塞运行 uvicorn。

    未在命令行给出的启动参数（监听地址、端口、数据/配置目录、自动启动工位、看板地址）
    从 config/settings.json 的 server 分组读取，命令行仍可逐项覆盖；看板地址还可用环境
    变量 BOARD_PLATFORM_URL。除了参数解析错误（argparse 抛 SystemExit）与端口占用
    （uvicorn 抛 OSError），不主动抛异常。
    """
    import uvicorn   # 延迟导入：只在真正启动服务时才需要，import 本模块做测试不依赖它
    _configure_logging()
    # --help 的一行摘要取模块 docstring 首行，改首行等于改帮助输出，注意别动
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--host', default=None, help='监听地址；不填用 config/settings.json 的 server.host')
    parser.add_argument('--port', type=int, default=None, help='监听端口；不填用 server.port')
    parser.add_argument('--data', type=Path, default=None, help='运营数据目录；不填用 server.data（默认 platform_data/）')
    parser.add_argument('--configs', type=Path, default=None, help='已发布配置根目录；不填用 server.configs')
    parser.add_argument('--autostart', nargs='*', default=None, help='启动时开始实时识别的工位；不填用 server.autostart')
    parser.add_argument('--board-url', default=None,
                        help='看板服务地址；不填依次用 BOARD_PLATFORM_URL、server.boardUrl')
    args = parser.parse_args()
    try:
        options = server_options(args)
    except ValueError as error:   # 参数不合法：按 argparse 的方式打印并退出（退出码 2）
        parser.error(str(error))
    target = options['board_url'] or '未配置（不向看板上报）'
    print(f"SOP Orin 工位端：http://{options['host']}:{options['port']}；上报看板：{target}", flush=True)
    # log_level 压到 warning：请求与取流都是高频路径，info 级在产线上会刷屏拖慢设备
    uvicorn.run(create_edge_app(options['data'], options['configs'], autostart=options['autostart'],
                                board_url=options['board_url']),
                host=options['host'], port=options['port'], log_level='warning')


if __name__ == '__main__':
    main()
