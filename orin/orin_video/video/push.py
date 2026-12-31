"""把相机原始画面推给看板：POST /api/edge/stations/<id>/video.jpg。

看板在检测服务未启动识别、停止或出错时用这张图维持实时画面；本服务单独运行，
检测服务的启停不影响这里推流。只在工位配置为相机源（rtsp/mvs/usb）时推，录像回放由看板本机播放。
边界：只发送编码后的 JPEG，不做识别与判定。
"""
import logging

import cv2

from video import protocol

log = logging.getLogger('video.push')
DEFAULT_QUALITY = 75


def encode(frame, width, quality=DEFAULT_QUALITY):
    """按看板预览宽度等比缩小并编码 JPEG；失败返回 None。"""
    height, original = frame.shape[0], frame.shape[1]
    if width and original > width:
        frame = cv2.resize(frame, (width, max(1, int(height * width / original))), interpolation=cv2.INTER_AREA)
    ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return buffer.tobytes() if ok else None


def video_url(board_url, station_id):
    """看板接收原始画面的接口地址（编码在 board_playback 同一协议里）。"""
    from urllib.parse import quote
    return f'{board_url.rstrip("/")}/api/edge/stations/{quote(station_id, safe="")}/video.jpg'


def send(board_url, station_id, data, token=None, timeout=5.0, poster=protocol.post):
    """发一帧给看板；失败只记 warning，由调用方按节奏重试，不抛到取流线程。"""
    try:
        poster(video_url(board_url, station_id), token=token, body=data, content_type='image/jpeg',
               timeout=timeout)
        return True
    except (ValueError, KeyError, OSError) as error:
        log.warning('工位 %s 原始画面推流失败：%s', station_id, error)
        return False
