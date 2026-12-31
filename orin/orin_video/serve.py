"""SOP Orin 视频流服务进程入口。

与检测服务（../orin_edge/serve.py）分开运行，独占相机：
- 相机源（RTSP/MVS/USB）持续取流，向看板推送原始画面；
- 工位启用录像时按墙钟切段落盘，PC 通过本服务的 /api/video/stations/<id>/recordings 拉取；
- 通过本机 /api/video/stations/<id>/frame.jpg 把最新画面供给检测服务做识别。
离线录像回放由看板本机播放、检测服务直接读文件，不经过本进程。

    python serve.py --edge-root ../orin_edge

配置不另存一份：默认读检测服务 config/local/.env 与 config/pushed/stations，保证两个服务一致。
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def main():
    """解析参数、装配应用并用 uvicorn.run 启动；端口默认 8781（检测服务是 8780）。"""
    parser = argparse.ArgumentParser(description='SOP Orin 视频流服务')
    parser.add_argument('--host', default=os.environ.get('VIDEO_HOST', '0.0.0.0'),
                        help='监听地址；也可用环境变量 VIDEO_HOST')
    parser.add_argument('--port', type=int, default=int(os.environ.get('VIDEO_PORT', '8781')),
                        help='监听端口；也可用环境变量 VIDEO_PORT（默认 8781）')
    parser.add_argument('--edge-root', type=Path, default=None,
                        help='检测服务根目录，读同一份 config/local/.env 与 config/pushed/stations；'
                             '不填用 ../orin_edge')
    parser.add_argument('--board-url', default=None,
                        help='看板地址；不填依次用 BOARD_PLATFORM_URL、server.boardUrl')
    args = parser.parse_args()
    edge_root = (args.edge_root or (ROOT.parent / 'orin_edge')).resolve()
    # 必须在导入 video.settings 之前指定共享 .env，SETTINGS 是导入时加载的
    os.environ.setdefault('VIDEO_ENV', str(edge_root / 'config' / 'local' / '.env'))
    import uvicorn

    from video.main import _configure_logging, create_app
    from video.settings import SETTINGS

    _configure_logging()
    board_url = args.board_url or os.environ.get('BOARD_PLATFORM_URL') or SETTINGS['server']['boardUrl']
    token = os.environ.get('SOP_EDGE_TOKEN') or None
    app = create_app(edge_root / 'config', edge_root / 'platform_data', board_url, token)
    print(f"SOP Orin 视频流服务：http://{args.host}:{args.port}；"
          f"配置目录：{edge_root / 'config'}；上报看板：{board_url or '未配置（不推原始画面）'}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning', timeout_graceful_shutdown=3)


if __name__ == '__main__':
    main()
