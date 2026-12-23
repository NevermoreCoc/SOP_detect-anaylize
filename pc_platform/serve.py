"""SOP PC 管理平台：工序编排与发布、工程离线验证、工单与模型下发、异常记录与报表。

模型训练、工序编排全部在这里完成；Orin 只做模型部署、TensorRT 转换、实时推理与本地
判定；看板只显示 Orin 上报的结果。下发入口是本服务的 `/api/stations/<id>/...`，
Orin 地址由 `--edge 工位=http://主机:端口` 指定；下发工位时同一份内容也发到看板，
看板地址由 `--board http://主机:端口` 指定（也可在页面上保存）。

    python serve.py --host 0.0.0.0 --edge station40=http://192.168.1.20:8780 --board http://192.168.1.10:8766

也可在 Python 内用 uvicorn.run 启动（等价于上面的命令行）：

    import uvicorn
    from app.api import create_app
    from app.station.deploy import parse_edges
    uvicorn.run(create_app(edges=parse_edges(['station40=http://192.168.1.20:8780']), board='http://192.168.1.10:8766'),
                host='0.0.0.0', port=8767, log_level='warning', timeout_graceful_shutdown=3)
"""
import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'backend'))

import uvicorn  # noqa: E402

import app.api as platform_api  # noqa: E402
from app import configs as sop_configs  # noqa: E402
from app.station.deploy import parse_edges  # noqa: E402
from app.storage import Store  # noqa: E402
from app.video.truth_timeline import TruthStore  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=platform_api.__doc__.splitlines()[0])
    parser.add_argument('--host', default='0.0.0.0', help='监听地址；产线局域网访问用 0.0.0.0')
    parser.add_argument('--port', type=int, default=8767)
    parser.add_argument('--configs', type=Path, help='已发布配置的根目录（默认 backend/app/）；试用发布时可指向一份副本')
    parser.add_argument('--data', type=Path, help='平台数据目录（默认 platform_data/）')
    parser.add_argument('--edge', nargs='*', default=[], metavar='工位=URL',
                        help='Orin 地址，用于下发换型、工单与模型，例如 station40=http://192.168.1.20:8780')
    parser.add_argument('--board', default=os.environ.get('BOARD_PLATFORM_URL'),
                        help='看板服务地址，下发工位时同时发一份，例如 http://192.168.1.10:8766')
    args = parser.parse_args()
    print(f'SOP 平台：http://{args.host}:{args.port}/', flush=True)
    app = platform_api.create_app(Store(args.data) if args.data else None,
                                  configs=args.configs or sop_configs.CONFIG_ROOT,
                                  truth=TruthStore(args.data / 'truth') if args.data else None,
                                  edges=parse_edges(args.edge), board=args.board)
    # 与看板、Orin 端保持一致：优雅关闭最多等 3 秒后强制收尾，避免 Ctrl+C 卡住
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning', timeout_graceful_shutdown=3)


if __name__ == '__main__':
    main()
