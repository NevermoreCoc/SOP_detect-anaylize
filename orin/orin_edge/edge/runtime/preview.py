"""预览渲染与预览线程：把最新帧画上对象框和标签，推给事件总线。"""
import functools
import threading
import time
import traceback
from pathlib import Path

from edge.runtime.tracker import EPS


FONT_PATHS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
              '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc')
ROTATIONS = (0, 90, 180, 270)


def rotate_preview(frame, boxes, rotation=0):
    """把画面按顺时针旋转，并把检测框坐标换到旋转后的画面上。

    先转画面再画框和标签，标签因此保持正向（不会跟着画面转歪）。
    参数：frame BGR 原帧；boxes [(bbox_xyxy, 标签), ...] 原帧坐标；rotation 0/90/180/270。
    返回：(旋转后的帧, 旋转后的 boxes)；rotation 为 0 或其他值时原样返回，不改坐标。
    """
    if rotation not in (90, 180, 270):
        return frame, boxes
    import cv2
    h, w = frame.shape[:2]
    if rotation == 90:
        image = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
        mapped = [((h - y1, x0, h - y0, x1), label) for (x0, y0, x1, y1), label in boxes]
    elif rotation == 180:
        image = cv2.rotate(frame, cv2.ROTATE_180)
        mapped = [((w - x1, h - y1, w - x0, h - y0), label) for (x0, y0, x1, y1), label in boxes]
    else:
        image = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
        mapped = [((y0, w - x1, y1, w - x0), label) for (x0, y0, x1, y1), label in boxes]
    return image, mapped


def labelled_boxes(records, binding, names, focus=None):
    """从一帧的检测记录里挑出属于工艺对象的框，并按工艺的叫法给出标签。

    参数：records 各模型的检测记录（模型名 → 含 predictions 的记录）；binding 工位绑定
    （objects 里登记模型与类别名）；names 对象名的展示名，缺就用对象 id；focus 只显示
    当前步骤需要的对象，给 None 时显示所有绑定对象。
    返回：[(bbox_xyxy, 标签), ...]；类别名对不上绑定的一律不画，避免把无关检测当证据。
    """
    found = []
    for obj, spec in binding.get('objects', {}).items():
        if focus is not None and obj not in focus:
            continue
        record = records.get(spec.get('model'))
        if not record or 'predictions' not in record:
            continue
        for p in record['predictions']:
            if p['class_name'] in spec.get('classes', ()):
                found.append((p['bbox_xyxy'], names.get(obj, obj)))
    return found


@functools.lru_cache(maxsize=4)
def label_font(size):
    """找一个能画中文的字体并缓存（按字号最多缓存 4 个）；找不到时返回 None。

    返回 None 不报错：这类机器上预览框照画、只是不写字，不因为缺字体就让实时识别起不来。
    """
    from PIL import ImageFont
    for path in FONT_PATHS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return None   # 没有中文字体：只画框不写字（在边缘机上装 fonts-noto-cjk 可解决）


def draw_preview(frame, boxes, width):
    """把一帧缩到指定宽度、画上对象框和中文标签，返回 JPEG 字节。

    参数：frame BGR 原帧；boxes 来自 labelled_boxes 的 (框, 标签)；width 目标宽度，
    比原帧宽时按原尺寸处理。
    返回：JPEG 字节；编码失败返回 None（预览丢一帧不影响判定）。
    标注重叠时标签画在框的上方，放不下就贴到画面顶部。
    """
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    image = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame.copy()
    for box, _ in boxes:
        x0, y0, x1, y1 = (int(v * scale) for v in box)
        cv2.rectangle(image, (x0, y0), (x1, y1), (255, 200, 60), 2)
    font = label_font(15)
    if boxes and font is not None:
        canvas = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        pen = ImageDraw.Draw(canvas)
        for box, label in boxes:
            x0, y0 = int(box[0] * scale), int(box[1] * scale)
            left, top, right, bottom = pen.textbbox((x0, 0), label, font=font)
            y = max(0, y0 - (bottom - top) - 6)
            pen.rectangle((x0, y, x0 + right - left + 8, y + bottom - top + 6), fill=(60, 200, 255))
            pen.text((x0 + 4, y + 3 - top), label, font=font, fill=(10, 10, 10))
        image = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return data.tobytes() if ok else None


def small_jpeg(frame, width=480):
    """把帧缩成小 JPEG 当关键帧；返回字节，编码失败返回 None。质量偏低是为省磁盘与上报带宽。"""
    import cv2
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    image = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return data.tobytes() if ok else None


class PreviewWorker:
    """预览线程：把“刚推理完的那一帧”连同它的检测框画好推给事件总线。

    预览是给人看的，不是证据：来不及画就丢掉旧的，绝不阻塞取流与判定。
    框和画面必须来自同一帧——用最新画面配上一次检测的结果，慢模型下框会明显滞后，
    所以采样线程每次推理完把 (帧, 记录) 一起交进来（offer），这里只画交进来的那一帧。
    超过 previewStaleS 没有新结果（加载中、暂停、识别异常）时退回原始画面，不带旧框。
    参数：runtime 所属的 StationRuntime，借用它的 source、settings、hub、preview 与 focus()。
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.records = {}          # 最近一次检测记录，供外部排查；画框只用 snapshot
        self.snapshot = None       # (序号, 帧, 帧时间, 记录)：最近一次推理完成的结果
        self.lock = threading.Lock()
        self.seq = 0
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name=f'preview-{runtime.station["id"]}', daemon=True)

    def start(self):
        """启动预览线程（守护线程，不阻住进程退出）。"""
        self.thread.start()

    def offer(self, frame, t, records):
        """采样线程交来刚推理完的那一帧和这一帧的检测记录；覆盖式只保留最新一份。

        参数：frame 推理用的原帧（这里复制一份，避免源复用缓冲）；t 帧时间；
        records 该帧的检测记录。复制在采样线程里做，预览线程只读，保证画面对应。
        """
        frame = frame.copy()
        with self.lock:
            self.seq += 1
            self.snapshot = (self.seq, frame, t, records)
            self.records = records

    def take(self):
        """取一份还没画过的最新结果；没有新结果返回 None。"""
        with self.lock:
            snapshot = self.snapshot
        if snapshot is None or snapshot[0] == getattr(self, 'drawn_seq', 0):
            return None
        self.drawn_seq = snapshot[0]
        return snapshot

    def run(self):
        """循环画预览：有新检测结果就画那一帧（框与画面严格对应），长时间没有结果才放原始画面。"""
        latest = self.runtime.source.latest
        every = 1.0 / self.runtime.settings['previewFps']
        stale = float(self.runtime.settings.get('previewStaleS', 1.0))
        next_frame, last = 1, -1e9
        last_snapshot, cadence = None, None
        try:
            while not self.stop_event.is_set():
                snapshot = self.take()
                if snapshot is not None:
                    _, frame, t, records = snapshot
                    if t - last < every - EPS:
                        self.stop_event.wait(max(0.005, every - (t - last)))
                        continue
                    boxes = labelled_boxes(records, self.runtime.binding, self.runtime.recipe.get('objects', {}),
                                           self.runtime.focus())
                    frame, boxes = rotate_preview(frame, boxes, getattr(self.runtime, 'preview_rotation', 0))
                    data = self.runtime.preview(frame, boxes, self.runtime.settings['previewWidth'])
                    if data:
                        self.runtime.hub.put_jpeg(data)
                    last = t
                    now = time.monotonic()
                    if last_snapshot is not None:
                        gap = now - last_snapshot
                        cadence = gap if cadence is None else 0.7 * cadence + 0.3 * gap
                    last_snapshot = now
                    continue
                # 没有新结果：推理慢是常态，先等；超过 max(停滞阈值, 3 倍检测周期) 才退回原始画面
                if last_snapshot is not None and time.monotonic() - last_snapshot < max(stale, 3.0 * (cadence or 0.0)):
                    self.stop_event.wait(0.05)
                    continue
                # 按帧号推进而不是按时间，避免同一帧被反复画；超时返回 None 就再等下一帧
                got = latest.at_or_after(0.0, timeout=0.5, frame_min=next_frame)
                if got is None:
                    continue
                frame, t, frame_no = got
                next_frame = frame_no + 1
                if t - last < every - EPS:
                    continue
                data = self.runtime.preview(frame, [], self.runtime.settings['previewWidth'])
                if data:
                    self.runtime.hub.put_jpeg(data)
                last = t
        except Exception as error:
            self.runtime.state, self.runtime.error = 'error', f'{type(error).__name__}: {error}'
            traceback.print_exc()
            self.runtime.stop_event.set()

    def stop(self):
        """停预览线程并最多等 2 秒；预览卡住不应拖慢整个工位的退出。"""
        self.stop_event.set()
        self.thread.join(timeout=2)
