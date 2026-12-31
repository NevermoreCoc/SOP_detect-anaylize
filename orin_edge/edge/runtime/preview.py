"""预览渲染与预览线程：把最新帧画上对象框和标签，推给事件总线。"""
import functools
import threading
import traceback
from pathlib import Path

from edge.runtime.tracker import EPS


FONT_PATHS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
              '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc')
ROTATIONS = (0, 90, 180, 270)
KEYFRAME_WIDTH = 1224   # 整批作业关键帧的最大宽度（海康相机实际输出宽度）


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


def draw_preview(frame, boxes, width, note=''):
    """把一帧缩到指定宽度、画上对象框和中文标签，返回 JPEG 字节。

    参数：frame BGR 原帧；boxes 来自 labelled_boxes 的 (框, 标签)；width 目标宽度，
    比原帧宽时按原尺寸处理；note 画在左下角的说明，给选不到正常画面的关键帧用。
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
    if (boxes or note) and font is not None:
        canvas = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        pen = ImageDraw.Draw(canvas)
        for box, label in boxes:
            x0, y0 = int(box[0] * scale), int(box[1] * scale)
            left, top, right, bottom = pen.textbbox((x0, 0), label, font=font)
            y = max(0, y0 - (bottom - top) - 6)
            pen.rectangle((x0, y, x0 + right - left + 8, y + bottom - top + 6), fill=(60, 200, 255))
            pen.text((x0 + 4, y + 3 - top), label, font=font, fill=(10, 10, 10))
        if note:
            large = label_font(max(18, canvas.width // 22))   # 工位屏上图很小，说明要大到看得见
            left, top, right, bottom = pen.textbbox((0, 0), note, font=large)
            y = canvas.height - (bottom - top) - 24
            pen.rectangle((0, y, right - left + 32, canvas.height), fill=(190, 60, 20))
            pen.text((16 - left, y + 12 - top), note, font=large, fill=(255, 255, 255))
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


def keyframe_jpeg(frame):
    """整批作业用的大图关键帧：最宽 KEYFRAME_WIDTH，看得清工具头；尚未转正，出图时由 draw_keyframe 处理。"""
    return small_jpeg(frame, KEYFRAME_WIDTH)


def draw_keyframe(data, boxes, frame_width, rotation=0, note=''):
    """把挑中的关键帧转正，框出工具与油箱摞，必要时写上说明；返回 JPEG 字节，解不开或编码失败返回 None。

    参数：data 环里的 JPEG；boxes [(框, 标签)]，按原始画面坐标；frame_width 原始画面宽，用来换算缩放。
    """
    import cv2
    import numpy as np
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None
    scale = frame.shape[1] / frame_width
    frame, boxes = rotate_preview(frame, [([v * scale for v in box], label) for box, label in boxes], rotation)
    return draw_preview(frame, boxes, frame.shape[1], note)


class PreviewWorker:
    """预览线程：在采样判定线程之外，按 previewFps 把源的最新帧画好推给事件总线。

    预览是给人看的，不是证据：来不及画就丢掉旧的，绝不阻塞取流与判定。
    参数：runtime 所属的 StationRuntime，借用它的 source、settings、hub、preview 与 focus()。
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.records = {}          # 采样线程每帧回填的检测记录，预览只读它画框
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name=f'preview-{runtime.station["id"]}', daemon=True)

    def start(self):
        """启动预览线程（守护线程，不阻住进程退出）。"""
        self.thread.start()

    def run(self):
        """循环取源的最新帧，按 previewFps 节流后画框编码并 put_jpeg；出错就把工位标成 error 并停掉自己。"""
        latest = self.runtime.source.latest
        every = 1.0 / self.runtime.settings['previewFps']
        next_frame, last = 1, -1e9
        try:
            while not self.stop_event.is_set():
                # 按帧号推进而不是按时间，避免同一帧被反复画；超时返回 None 就再等下一帧
                got = latest.at_or_after(0.0, timeout=0.5, frame_min=next_frame)
                if got is None:
                    continue
                frame, t, frame_no = got
                next_frame = frame_no + 1
                if t - last < every - EPS:
                    continue
                boxes = labelled_boxes(self.records, self.runtime.binding, self.runtime.recipe.get('objects', {}),
                                       self.runtime.focus())
                frame, boxes = rotate_preview(frame, boxes, getattr(self.runtime, 'preview_rotation', 0))
                data = self.runtime.preview(frame, boxes, self.runtime.settings['previewWidth'])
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
