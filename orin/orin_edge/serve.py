"""Orin 工位端进程入口。

被 systemd 或命令行调用，例如：

    python serve.py --host 0.0.0.0 --port 8780 --autostart station40

也可在 Python 内用 uvicorn.run 启动（等价于上面的命令行）：

    import uvicorn
    from edge.main import create_edge_app
    uvicorn.run(create_edge_app(data=..., configs=..., autostart=['station40']),
                host='0.0.0.0', port=8780, log_level='warning', timeout_graceful_shutdown=3)

本文件解析命令行、装配 FastAPI 应用并用 uvicorn.run 启动；接口、运行时、判定都在 edge/ 下。
"""
import argparse
from pathlib import Path

import uvicorn

from edge import main as edge_main


def main():
    """命令行入口：解析参数、打印监听与上报地址，然后阻塞运行 uvicorn。

    未在命令行给出的启动参数（监听地址、端口、数据/配置目录、自动启动工位、看板地址）
    从 config/local/.env 的 server 分组读取，命令行仍可逐项覆盖；看板地址还可用环境
    变量 BOARD_PLATFORM_URL。除了参数解析错误（argparse 抛 SystemExit）与端口占用
    （uvicorn 抛 OSError），不主动抛异常。
    """
    edge_main._configure_logging()
    # --help 的一行摘要取 edge/main.py docstring 首行，改首行等于改帮助输出，注意别动
    parser = argparse.ArgumentParser(description=edge_main.__doc__.splitlines()[0])
    parser.add_argument('--host', default=None, help='监听地址；不填用 config/local/.env 的 server.host')
    parser.add_argument('--port', type=int, default=None, help='监听端口；不填用 server.port')
    parser.add_argument('--data', type=Path, default=None, help='运营数据目录；不填用 server.data（默认 platform_data/）')
    parser.add_argument('--configs', type=Path, default=None, help='已发布配置根目录；不填用 server.configs')
    parser.add_argument('--autostart', nargs='*', default=None, help='启动时开始实时识别的工位；不填用 server.autostart')
    parser.add_argument('--board-url', default=None,
                        help='看板服务地址；不填依次用 BOARD_PLATFORM_URL、server.boardUrl')
    args = parser.parse_args()
    try:
        options = edge_main.server_options(args)
    except ValueError as error:   # 参数不合法：按 argparse 的方式打印并退出（退出码 2）
        parser.error(str(error))
    target = options['board_url'] or '未配置（不向看板上报）'
    print(f"SOP Orin 工位端：http://{options['host']}:{options['port']}；上报看板：{target}", flush=True)
    # log_level 压到 warning：请求与取流都是高频路径，info 级在产线上会刷屏拖慢设备
    # SSE / MJPEG / WebSocket 是长连接，优雅关闭最多等 3 秒后强制收尾，避免 Ctrl+C 停不下来
    uvicorn.run(edge_main.create_edge_app(options['data'], options['configs'], autostart=options['autostart'],
                                          board_url=options['board_url']),
                host=options['host'], port=options['port'], log_level='warning', timeout_graceful_shutdown=3)


if __name__ == '__main__':
    main()
