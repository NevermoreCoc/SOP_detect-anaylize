"""每工位的最新一帧 + 长轮询 + 按需 JPEG 编码缓存。

职责与位置：视频流服务取到相机帧后写入 FrameHub；检测服务通过
`GET /api/video/stations/<id>/frame.jpg?after=<帧号>&timeout=<秒>` 长轮询取画面，
看板推流也从这里取 JPEG。只留最新一帧：慢的消费者拿到的是当下画面，不会积压。
边界：只做帧缓存与编码，不做识别、判定与录像（录像在 recorder.py）。
"""
import threading
import time

import cv2

DEFAULT_QUALITY = 85


def encode_jpeg(frame, width=0, quality=DEFAULT_QUALITY):
    """把 BGR 帧编码成 JPEG；width 大于 0 且小于原宽时先等比缩小（高不取偶，JPEG 无此限制）。"""
    if width and frame.shape[1] > width:
        height = max(1, int(round(frame.shape[0] * width / frame.shape[1])))
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
    ok, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return buffer.tobytes() if ok else None


class FrameHub:
    """单工位的帧信箱：写覆盖式，读可指定“只要比这个帧号新的帧”。"""

    def __init__(self):
        self.cond = threading.Condition()
        self.frame, self.t, self.wall, self.no = None, None, None, 0
        self.encode_lock = threading.Lock()
        self._jpeg, self._jpeg_key = None, None

    def put(self, frame, t, wall):
        """写入最新一帧并唤醒等待者；旧帧直接丢弃。t 是流时间（秒），wall 是墙上时间（Unix 秒）。"""
        with self.cond:
            self.frame, self.t, self.wall = frame, float(t), float(wall)
            self.no += 1
            self.cond.notify_all()

    def latest(self, after=0, timeout=0.0):
        """等帧号大于 after 的最新一帧，返回 (frame, 帧号, 流时间, 墙上时间)；超时返回 None。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.cond:
            while self.frame is None or self.no <= int(after):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)
            return self.frame, self.no, self.t, self.wall

    def jpeg(self, after=0, timeout=0.0, width=0, quality=DEFAULT_QUALITY):
        """等新帧并编码成 JPEG，返回 (jpeg bytes, 帧号, 流时间, 墙上时间)；超时返回 None。

        同一帧同一宽高只编码一次：检测服务按采样节奏反复取同一帧时不会重复付编码代价。
        """
        got = self.latest(after, timeout)
        if got is None:
            return None
        frame, no, t, wall = got
        key = (no, int(width or 0), int(quality))
        with self.encode_lock:
            if self._jpeg_key == key:
                return self._jpeg, no, t, wall
            data = encode_jpeg(frame, width, quality)
            if data is None:
                return None
            self._jpeg, self._jpeg_key = data, key
            return data, no, t, wall

    def state(self):
        """给状态接口用：当前帧号与时间；还没收到帧时 frame 为 0。"""
        with self.cond:
            return {'frame': self.no, 'timeS': self.t, 'wall': self.wall}
