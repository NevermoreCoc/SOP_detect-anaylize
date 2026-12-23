"""SOP Orin 独立视频推流进程入口。

与识别服务 serve.py 分开运行：只要本进程在，工位配置为相机源（RTSP/MVS/USB）时就会持续向看板
推送原始实时画面。识别服务正常运行时本进程自动停手，把相机让给识别运行时；识别服务未启动、
退出、停止或出错时，看板视频显示不受影响，只是不再有检测与判定。
离线录像由 PC 下发时上传到看板本机，不在本进程推流。

    python video_serve.py --edge-url http://127.0.0.1:8780

也可在 Python 内启动（等价于命令行）：

    import video_serve
    video_serve.run()
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from edge.reporting.standby_video import StandbyVideo  # noqa: E402
from edge.tools import config as edge_config  # noqa: E402
from edge.tools.paths import ROOT as EDGE_ROOT  # noqa: E402
from edge.tools.settings import SETTINGS  # noqa: E402


def edge_active(edge_url):
    """给 StandbyVideo 的检查函数：识别服务可达且状态为启动中/运行中时不让独立推流抢相机。"""
    base = edge_url.rstrip('/')

    def check(station_id):
        url = f'{base}/api/edge/stations/{quote(station_id, safe="")}/live'
        try:
            with urllib.request.urlopen(url, timeout=1.0) as response:
                data = json.loads(response.read().decode('utf-8'))
        except (OSError, ValueError, urllib.error.URLError, TimeoutError):
            return False
        return data.get('state') in ('starting', 'loading', 'running')
    return check


def build(board_url=None, edge_url='http://127.0.0.1:8780', configs=None, data=None, token=None, settings=None):
    settings = settings or SETTINGS
    server = settings['server']
    configs = Path(configs) if configs else (EDGE_ROOT / server['configs'])
    data = Path(data) if data else (EDGE_ROOT / server['data'])
    board_url = board_url or server.get('boardUrl')
    token = os.environ.get('SOP_EDGE_TOKEN') if token is None else token
    return StandbyVideo(configs, data / 'stations', board_url, token, settings=settings,
                        active_check=edge_active(edge_url), poll_s=0.25)


def run(argv=None):
    settings = SETTINGS
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--board-url', default=None, help='看板地址；不填用 config/local/.env 的 server.boardUrl')
    parser.add_argument('--edge-url', default='http://127.0.0.1:8780', help='识别服务地址（默认 http://127.0.0.1:8780）')
    parser.add_argument('--configs', type=Path, default=None, help='已发布配置根目录（默认 config/）')
    parser.add_argument('--data', type=Path, default=None, help='数据目录（默认 platform_data/）')
    args = parser.parse_args(argv)
    video = build(args.board_url, args.edge_url, args.configs, args.data, settings=settings)
    if not video.board_url:
        print('未配置看板地址（server.boardUrl 或 --board-url），独立视频推流未启动', flush=True)
        return
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    print(f'SOP Orin 独立视频推流：识别服务 {args.edge_url}；上报看板 {video.board_url}', flush=True)
    video.start()
    try:
        while not stop.is_set():
            time.sleep(0.5)
    finally:
        video.stop_all()


if __name__ == '__main__':
    run()
