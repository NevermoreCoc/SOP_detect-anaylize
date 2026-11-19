"""Open a station's camera the way the runtime does and report decoder, resolution, frame rate and lag.

Credentials come from the station config's `credentials` (environment or
secrets.json), never from the command line, so they stay out of shell history.

    python deploy/orin/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def summarize(stamps, started):
    """Frame rate and first-frame delay from monotonic receive times."""
    if not stamps:
        return {'frames': 0, 'fps': None, 'firstFrameS': None}
    span = stamps[-1] - stamps[0]
    return {'frames': len(stamps), 'fps': round((len(stamps) - 1) / span, 2) if span > 0 else None,
            'firstFrameS': round(stamps[0] - started, 2)}


def main():
    import cv2
    from prototype_sop.board import stations, video_source
    from prototype_sop.platform_store import DATA
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--station', required=True)
    parser.add_argument('--decoder', choices=video_source_choices(), help='覆盖工位配置里的 decoder')
    parser.add_argument('--seconds', type=float, default=10)
    parser.add_argument('--snapshot', type=Path, help='保存最后一帧')
    parser.add_argument('--data', type=Path, default=DATA, help='平台数据目录（secrets.json 在其下 stations/<id>/）')
    args = parser.parse_args()
    station = stations.load(args.station)
    source = dict(station['source'])
    if source['kind'] != 'rtsp':
        parser.error('该工位的视频源不是 rtsp')
    if args.decoder:
        source['decoder'] = args.decoder
    print(f"相机：{source['url']}（账号从 {source.get('credentials')} 读取）")
    print(f"本机：Jetson={video_source.is_jetson()}，OpenCV GStreamer={video_source.has_gstreamer()}")
    url = stations.stream_url(station, args.data / 'stations')
    started = time.monotonic()
    cap, decoder = video_source.open_rtsp(url, source)
    print(f'解码方式：{decoder}')
    if not cap.isOpened():
        print('打不开视频流：检查地址、账号、网络，以及 codec（海康 H.265 需 "codec": "h265"）')
        sys.exit(1)
    stamps, frame = [], None
    while time.monotonic() - started < args.seconds:
        ok, image = cap.read()
        if not ok:
            print('读帧失败，视频流中断')
            break
        frame = image
        stamps.append(time.monotonic())
    cap.release()
    result = summarize(stamps, started)
    size = f'{frame.shape[1]}×{frame.shape[0]}' if frame is not None else '—'
    print(f"分辨率 {size}，{result['frames']} 帧，{result['fps']} 帧/秒，首帧 {result['firstFrameS']} 秒")
    if args.snapshot and frame is not None:
        cv2.imwrite(str(args.snapshot), frame)
        print(f'已保存：{args.snapshot}')


def video_source_choices():
    from prototype_sop.board.stations import DECODERS
    return DECODERS


if __name__ == '__main__':
    main()
