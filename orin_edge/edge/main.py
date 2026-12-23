"""Orin 工位端服务装配：FastAPI 应用。

采集、推理与判定都在本机完成，断网照常运行。PC 通过 REST 下发工艺、工单与模型
（/api/edge/...），看板通过 MJPEG、SSE 与 WebSocket 订阅结果。本文件只做装配：
在生命周期里起停上报与工位、把 ValueError / KeyError 映射成 400 / 404、挂上路由；
判定在 edge/judging/kernel.py，路由实现在 edge/tools/api.py，看板页面与统计不在本仓库。

进程入口是仓库根目录的 `serve.py`（`python serve.py`）。
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

import edge.tools.config
import edge.records.videos
from edge.tools.api import edge_router
from edge.tools.paths import ROOT
from edge.records.cycles import CycleStore
from edge.reporting.uplink import EdgeUplink
from edge.runtime.live import LiveManager
from edge.runtime.watchdog import ServiceWatchdog
from edge.tools.settings import SETTINGS
from edge.station import stations
from edge.tools.storage import DATA

log = logging.getLogger('edge.main')


def _configure_logging():
    """服务进程的日志出口：级别取环境变量 EDGE_LOG_LEVEL（默认 INFO），格式带时间与模块名。

    只配一次根 logger；uvicorn 自己的日志器由 uvicorn.run 的 log_level 控制，互不覆盖。
    参数 / 配置错误由异常处理器统一记 warning，PC 下发出错时在 journalctl 里能直接看到原因。
    """
    logging.basicConfig(level=os.environ.get('EDGE_LOG_LEVEL', 'INFO').upper(),
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')


def create_edge_app(data=DATA, configs=edge.tools.config.CONFIG_ROOT, registry=edge.records.videos.REGISTRY, root=ROOT,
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
    settings = settings or SETTINGS   # 缺省用进程级参数，即 config/local/.env + DEFAULTS
    cycle_store = CycleStore(Path(data) / 'stations')
    live = live or LiveManager(cycle_store, configs, Path(data) / 'stations', registry, root,
                               lambda: edge.tools.config.load_library(configs)['atoms'], app_settings=settings,
                               board_url=board_url)
    token = os.environ.get('SOP_EDGE_TOKEN') if token is None else token
    uplink = uplink or (EdgeUplink(board_url, cycle_store, token, settings=settings) if board_url else None)
    if uplink:
        # 每个工位挂上自己的事件总线与状态快照，看板断线重连后能立刻拿到当前状态
        for station_id in stations.list_ids(configs):
            uplink.attach(station_id, live.hub(station_id), lambda sid=station_id: live.status(sid),
                          lambda rotation, sid=station_id: live.set_preview_rotation(sid, rotation))


    @asynccontextmanager
    async def lifespan(app):
        # 顺序有讲究：先起上报再起工位，避免最初的几个事件丢掉；收尾反过来，
        # 先停看门狗并把工位全停掉再关上报，保证最后一条轮记录还有机会送出
        health_check = getattr(live, 'watchdog_health', None) or (lambda: (True, 'ok'))
        watchdog = ServiceWatchdog(health_check, loop=asyncio.get_running_loop())
        app.state.watchdog = watchdog
        if uplink:
            uplink.start()
        # 先恢复上次的运行状态（持久化优先，没记录的工位退回 autostart 默认项），
        # 这样 Orin 或看板服务重启恢复后，看板进来看到的还是操作员上次配置的启停 / 暂停态
        live.restore(autostart)
        watchdog.start()
        watchdog.notify_ready()
        yield
        watchdog.notify_stopping()
        watchdog.stop()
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

    app.include_router(edge_router(cycle_store, Path(configs), live=live,
                                   video_store=Path(data) / 'videos', video_registry=registry))
    return app


def server_options(options, defaults=None, env=None):
    """合成最终启动参数：命令行 > 环境变量 BOARD_PLATFORM_URL（仅看板地址）> config/local/.env > 内置默认值。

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



