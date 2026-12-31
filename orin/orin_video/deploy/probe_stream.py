"""按运行时的方式打开工位相机，报告解码方式、分辨率、帧率与首帧延迟。

账号来自工位配置的 credentials（环境变量或 secrets.json），不走命令行，免得留在 shell 历史里。
依赖 cv2 与工位配置的视频源；支持 kind 为 rtsp（海康网络相机）、mvs（海康 USB3 Vision 工业相机）与 usb（UVC）的工位。
边界：只探测取流，不做识别与判定；不写配置，快照另外按 --snapshot 保存。

    python deploy/probe_stream.py --station station40 --seconds 10 --snapshot /tmp/station40.jpg
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def summarize(stamps, started):
    """由单调时钟的收帧时刻算帧率与首帧延迟。

    stamps 为各帧接收时刻列表，started 为开始时刻；一帧都没收到时 frames 为 0、帧率与首帧延迟为 None，
    只收到一帧时算不出帧率，也给 None。
    """
    if not stamps:
        return {'frames': 0, 'fps': None, 'firstFrameS': None}
    span = stamps[-1] - stamps[0]
    return {'frames': len(stamps), 'fps': round((len(stamps) - 1) / span, 2) if span > 0 else None,
            'firstFrameS': round(stamps[0] - started, 2)}


def main():
    """命令行入口：解析参数、按运行时的方式打开视频源、统计到 --seconds 为止的帧并在需要时存快照。

    非 rtsp／usb 工位由 parser.error 直接退出（退出码 2）；打不开视频流会打印排查提示并以退出码 1 结束；
    中途读帧失败只打印提示、停止读取，仍然输出已收到的统计。
    """
    import cv2

    from video import stations
    from video import camera as video_source
    from video.paths import ROOT as VIDEO_ROOT
    DATA = VIDEO_ROOT.parent / 'orin_edge' / 'platform_data'
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--station', required=True)
    parser.add_argument('--decoder', choices=video_source_choices(), help='覆盖工位配置里的 decoder（仅 rtsp）')
    parser.add_argument('--seconds', type=float, default=10)
    parser.add_argument('--snapshot', type=Path, help='保存最后一帧')
    parser.add_argument('--configs', type=Path, default=VIDEO_ROOT.parent / 'orin_edge' / 'config',
                        help='配置根目录（读 config/pushed/stations，默认 ../orin_edge/config）')
    parser.add_argument('--data', type=Path, default=DATA, help='平台数据目录（secrets.json 在其下 stations/<id>/）')
    args = parser.parse_args()
    station = stations.load(args.station, args.configs)
    source = dict(station['source'])
    if source['kind'] not in ('rtsp', 'mvs', 'usb'):
        parser.error('该工位的视频源不是 rtsp、mvs 或 usb')
    if args.decoder and source['kind'] != 'rtsp':
        parser.error('--decoder 只对 rtsp 视频源有效（mvs 走 MVS SDK，usb 走 V4L2）')
    if args.decoder:
        source['decoder'] = args.decoder
    print(f"本机：Jetson={video_source.is_jetson()}，OpenCV GStreamer={video_source.has_gstreamer()}")
    started = time.monotonic()
    if source['kind'] == 'rtsp':
        print(f"相机：{source['url']}（账号从 {source.get('credentials')} 读取）")
        url = stations.stream_url(station, args.data / 'stations')
        cap, decoder = video_source.open_rtsp(url, source)
    elif source['kind'] == 'mvs':
        print(f"相机：MVS USB3 Vision，序列号 {source.get('serial') or '自动选择'}")
        cap, decoder = video_source.open_mvs(source)
        if cap.model:
            print(f"识别到：{cap.model}（{cap.serial}）")
    else:
        print(f"相机：USB {source['device']}（V4L2）")
        cap, decoder = video_source.open_usb(source)
    print(f'解码方式：{decoder}')
    if not cap.isOpened():
        print('打不开视频流：RTSP 检查地址、账号、网络与 codec（海康 H.265 需 "codec": "h265"）；'
              'MVS 检查 MVS SDK、序列号、相机 USB3 连接与是否被 MVS 客户端占用；'
              'USB 检查设备号 /dev/videoN、权限（video 组）与是否被其他程序占用')
        if getattr(cap, 'error', None):
            print(f'原因：{cap.error}')
        sys.exit(1)
    stamps, frame = [], None
    while time.monotonic() - started < args.seconds:
        ok, image = cap.read()
        if not ok:
            if getattr(cap, 'recoverable', False):
                continue        # 暂时没新帧（MVS 超时），继续等
            print('读帧失败，视频流中断')
            break
        frame = image
        stamps.append(time.monotonic())
    # 自动曝光/增益要跑几秒才稳定，这里在取流结束后回读，便于把数值固化成固定参数
    settings = cap.settings() if callable(getattr(cap, 'settings', None)) else {}
    cap.release()
    result = summarize(stamps, started)
    size = f'{frame.shape[1]}×{frame.shape[0]}' if frame is not None else '—'
    print(f"分辨率 {size}，{result['frames']} 帧，{result['fps']} 帧/秒，首帧 {result['firstFrameS']} 秒")
    if settings:
        print('相机参数：' + '，'.join(f'{key}={value}' for key, value in settings.items()))
    if args.snapshot and frame is not None:
        cv2.imwrite(str(args.snapshot), frame)
        print(f'已保存：{args.snapshot}')


def video_source_choices():
    """返回工位配置里可选的解码方式（stations.DECODERS），供 --decoder 的 choices 使用。"""
    from video.stations import DECODERS
    return DECODERS


if __name__ == '__main__':
    main()
