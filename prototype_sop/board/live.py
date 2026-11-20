"""Live station runtime: frames → facts → recognition → kernel, cut into cycles, written as cycle records.

CycleTracker (no vision imports) keeps the facts of the open cycle and, every
`judgeEveryS`, re-runs recognition_engine and an open-window sop_kernel
judgment over "cycle start → now" — the same functions as an offline run, no
incremental re-implementation. Cycle split (user decision 2026-11-19, mode
kernel_complete): a cycle starts with the first recognized step action after
the previous cycle, ends when the kernel reports every requirement complete,
or as incomplete after `idleTimeoutS` without any step action. Mode external
starts and ends only on request (scan, button, PLC; for now the board).

StationRuntime is the thread around it: video source, models (FrameFacts),
preview JPEG, keyframes, cycle records and the event hub the board listens to.
"""
import asyncio
import collections
import datetime
import functools
import threading
import time
import traceback
from pathlib import Path

from prototype_sop.board import cycles, stations
from prototype_sop.board.judging import closed_judgment, cycle_view, open_state

IDLE_LOOKBACK_S = 30.0
KEYFRAME_EVERY_S = 0.5
EPS = 1e-6


def recognition_observer(recipe, binding, source_id, frame_size, development_trust=()):
    """Observations of a window of buffered facts, by recognition_engine (the platform's only recognizer)."""
    from recognition_engine import build_frames, recognize

    def observe(facts, start_s, end_s):
        frames = build_frames(facts, binding, frame_size, start_s, end_s + EPS)
        if not frames:
            return []
        return recognize(frames, recipe, binding, development_trust, source_id)[0]
    return observe


class CycleTracker:
    def __init__(self, recipe, binding, atoms, source_id, cycle, observe, models=None):
        self.recipe, self.binding, self.atoms, self.source_id = recipe, binding, atoms, source_id
        self.mode, self.idle_timeout = cycle['mode'], cycle.get('idleTimeoutS')
        self.max_duration = cycle.get('maxDurationS')
        self.observe = observe
        self.facts = {m: {} for m in (models or binding['models'])}
        self.state, self.start, self.last_end, self.now = 'idle', None, None, None
        self.observations, self.snapshot, self.count = [], None, 0
        self.manual = None

    # input -------------------------------------------------------------------
    def add(self, t, records):
        for model, record in records.items():
            self.facts.setdefault(model, {})[round(t, 3)] = record
        self.now = t

    def request(self, action):
        """'start' or 'end' the cycle at the next step (external signals, or the board)."""
        if action not in ('start', 'end'):
            raise ValueError('action 必须是 start 或 end')
        if action == 'start' and self.state == 'running':
            raise ValueError('已有一轮在进行')
        if action == 'end' and self.state != 'running':
            raise ValueError('当前没有进行中的轮')
        self.manual = action

    # judging -----------------------------------------------------------------
    def trim(self, before):
        for records in self.facts.values():
            for t in [t for t in records if t < before - EPS]:
                del records[t]

    def view(self, end_s):
        return cycle_view(self.recipe, self.binding, self.atoms, self.observations, self.source_id, self.start,
                          max(end_s, self.start + 1e-3))

    def step(self, now=None):
        """Advance to `now`; returns (events, closed) where closed is the finished cycle or None."""
        now = self.now if now is None else now
        if now is None:
            return [], None
        events = []
        if self.state == 'idle':
            floor = max(now - IDLE_LOOKBACK_S, self.last_end if self.last_end is not None else -1e9)
            self.trim(floor)
            started = None
            if self.manual == 'start':
                started, self.manual = now, None
            elif self.mode == 'kernel_complete':
                found = [o for o in self.observe(self.facts, floor, now)
                         if o.get('action') and (self.last_end is None or o['start_s'] >= self.last_end - EPS)]
                if found:
                    started = min(o['start_s'] for o in found)
            if started is None:
                return events, None
            self.state, self.start, self.count = 'running', started, self.count + 1
            self.snapshot = None
            events.append({'type': 'cycle_started', 't': started, 'n': self.count})
        self.observations = [o for o in self.observe(self.facts, self.start, now) if o['start_s'] >= self.start - EPS]
        state = open_state(self.view(now), now)
        events += self.changes(state)
        self.snapshot = state
        end, reason = self.end_of_cycle(state, now)
        if end is None:
            return events, None
        return events, self.close(end, reason)

    def end_of_cycle(self, state, now):
        if self.manual == 'end':
            self.manual = None
            return now, 'manual'
        if self.mode == 'kernel_complete' and state['complete']:
            return max(state['completionS'] or now, self.start + 1e-3), 'complete'
        activity = max((o['end_s'] for o in self.observations if o.get('action')), default=self.start)
        if self.mode == 'kernel_complete' and self.idle_timeout and now - activity >= self.idle_timeout:
            return max(activity, self.start + 1e-3), 'idle_timeout'
        if self.max_duration and now - self.start >= self.max_duration:
            return now, 'max_duration'
        return None, None

    def changes(self, state):
        before = self.snapshot
        events = [{'type': 'state', **state}]
        old = {(n['check'], n['target']): n['state'] for n in before['nodes']} if before else {}
        for n in state['nodes']:
            if n['state'] == 'done' and old.get((n['check'], n['target'])) != 'done':
                events.append({'type': 'step_done', 't': state['t'], 'check': n['check'], 'target': n['target'],
                               'name': n['name']})
        seen = {(i['type'], i.get('label'), i.get('target_id')) for i in before['issues']} if before else set()
        for issue in state['issues']:
            if (issue['type'], issue.get('label'), issue.get('target_id')) not in seen:
                events.append({'type': 'issue', 't': state['t'], **issue})
        return events

    def force_close(self, reason):
        """Close the open cycle at the last frame (the source ended or went away)."""
        if self.state != 'running':
            return None
        self.observations = [o for o in self.observe(self.facts, self.start, self.now)
                             if o['start_s'] >= self.start - EPS]
        return self.close(max(self.now, self.start + 1e-3), reason)

    def close(self, end, reason):
        observations = [o for o in self.observations if o['start_s'] < end - EPS]
        self.observations = observations
        judgment = closed_judgment(self.view(end))
        closed = {'start': self.start, 'end': end, 'reason': reason, 'judgment': judgment,
                  'observations': observations, 'n': self.count}
        self.state, self.last_end, self.start, self.snapshot = 'idle', end, None, None
        self.observations = []
        self.trim(end)
        return closed

    def status(self):
        return {'state': self.state, 'start': self.start, 'now': self.now, 'cycles': self.count,
                'snapshot': self.snapshot}


class EventHub:
    """Fan-out of runtime events to SSE listeners (asyncio queues), fed from the runtime thread."""

    def __init__(self, size=200):
        self.listeners, self.lock = set(), threading.Lock()
        self.size, self.last_state = size, None
        self.jpeg, self.jpeg_seq, self.jpeg_cond = None, 0, threading.Condition()

    def subscribe(self):
        queue = asyncio.Queue(self.size)
        entry = (asyncio.get_running_loop(), queue)
        with self.lock:
            self.listeners.add(entry)
        return entry

    def unsubscribe(self, entry):
        with self.lock:
            self.listeners.discard(entry)

    def publish(self, event):
        if event['type'] == 'state':
            self.last_state = event
        with self.lock:
            listeners = list(self.listeners)
        for loop, queue in listeners:
            try:
                loop.call_soon_threadsafe(self._offer, queue, event)
            except RuntimeError:   # listener's loop closed
                self.unsubscribe((loop, queue))

    @staticmethod
    def _offer(queue, event):
        if queue.full():
            queue.get_nowait()   # a slow page loses the oldest event, never blocks the runtime
        queue.put_nowait(event)

    def put_jpeg(self, data):
        with self.jpeg_cond:
            self.jpeg, self.jpeg_seq = data, self.jpeg_seq + 1
            self.jpeg_cond.notify_all()


FONT_PATHS = ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
              '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
              '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc')


def labelled_boxes(records, binding, names, focus=None):
    """(box, label) of the detections that are recipe objects, named as the recipe names them.

    `focus` limits them to the objects the current step needs; None shows every bound object.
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
    from PIL import ImageFont
    for path in FONT_PATHS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return None   # no CJK font: boxes are drawn without text (install fonts-noto-cjk on the edge box)


def draw_preview(frame, boxes, width):
    """Downscaled frame with named boxes, as JPEG bytes."""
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
    import cv2
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    image = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return data.tobytes() if ok else None


class StationRuntime:
    """One station's live loop in a background thread."""

    def __init__(self, station, recipe, binding, atoms, source_factory, facts_factory, cycle_store, hub,
                 observe=None, preview=draw_preview, keyframe=small_jpeg, clock=time.monotonic, engine_fingerprints=None):
        self.station, self.recipe, self.binding, self.atoms = station, recipe, binding, atoms
        self.settings = stations.runtime(station)
        self.source_factory, self.facts_factory = source_factory, facts_factory
        self.cycle_store, self.hub, self.observe = cycle_store, hub, observe
        self.preview, self.keyframe, self.clock = preview, keyframe, clock
        self.engine_fingerprints = engine_fingerprints or {}
        self.source_id = stations.source_id(station, binding)
        self.state, self.error, self.source, self.tracker = 'starting', None, None, None
        self.stop_event, self.thread = threading.Event(), None
        self.processed, self.rate, self.lag, self.last_cycle = 0, None, None, None
        self.ring = collections.deque()
        self.pending = []

    def start(self):
        self.thread = threading.Thread(target=self.run, name=f'station-{self.station["id"]}', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=15)

    def request(self, action):
        if self.tracker is None:
            raise ValueError('实时识别尚未就绪')
        self.tracker.request(action)

    def status(self):
        return {'state': self.state, 'error': self.error,
                'source': self.source.describe() if self.source else None,
                'samplesPerS': self.rate, 'processed': self.processed,
                'cycle': self.tracker.status() if self.tracker else None, 'lastCycle': self.last_cycle,
                'recordSource': self.record_source()}

    def record_source(self):
        return 'live' if self.station['source']['kind'] == 'rtsp' else 'replay'

    def run(self):
        facts = None
        try:
            self.state = 'loading'
            facts = self.facts_factory()
            self.source = self.source_factory()
            size = self.source.size
            if self.observe is None:
                self.observe = recognition_observer(self.recipe, self.binding, self.source_id, size,
                                                    self.station.get('developmentTrust', ()))
            self.tracker = CycleTracker(self.recipe, self.binding, self.atoms, self.source_id, self.station['cycle'],
                                        self.observe)
            self.state = 'running'
            self.loop(facts)
            if self.tracker.state == 'running':
                # Stopped by hand mid-cycle: the partial cycle is not a result, so it is not recorded.
                self.hub.publish({'type': 'cycle_discarded', 'station': self.station['id'], 'start': self.tracker.start})
            self.state = 'stopped'
        except Exception as error:   # shown on the board; the service keeps running
            self.state, self.error = 'error', f'{type(error).__name__}: {error}'
            traceback.print_exc()
        finally:
            if self.source:
                self.source.close()
            if facts is not None:
                facts.close()

    def loop(self, facts):
        interval, judge_every = self.settings['sampleIntervalS'], self.settings['judgeEveryS']
        preview_every = 1.0 / self.settings['previewFps']
        next_t, last_judge, last_preview, last_key = 0.0, None, -1e9, -1e9
        window_start, window_count = self.clock(), 0
        while not self.stop_event.is_set():
            got = self.source.frame_at_or_after(next_t, timeout=1.0)
            if got is None:
                if getattr(self.source, 'state', None) == 'ended':
                    self.finish()
                    return
                continue
            frame, t = got
            records = facts.sample(frame, round(t, 3), t)
            self.tracker.add(t, records)
            self.processed += 1
            window_count += 1
            next_t = t + interval
            if t - last_preview >= preview_every:
                data = self.preview(frame, labelled_boxes(records, self.binding, self.recipe.get('objects', {}),
                                                          self.focus()), self.settings['previewWidth'])
                if data:
                    self.hub.put_jpeg(data)
                last_preview = t
            if t - last_key >= KEYFRAME_EVERY_S:
                data = self.keyframe(frame)
                if data:
                    self.ring.append((t, data))
                last_key = t
            if last_judge is None or t - last_judge >= judge_every:
                self.judge(t)
                last_judge = t
            elapsed = self.clock() - window_start
            if elapsed >= 2.0:
                self.rate, window_start, window_count = round(window_count / elapsed, 2), self.clock(), 0

    def judge(self, t):
        events, closed = self.tracker.step(t)
        for event in events:
            self.hub.publish({**event, 'station': self.station['id']})
        if closed:
            self.publish_closed(self.write(closed))
        keep_from = (self.tracker.start if self.tracker.state == 'running' else t) - IDLE_LOOKBACK_S
        while self.ring and self.ring[0][0] < keep_from:
            self.ring.popleft()

    def focus(self):
        """Objects of the steps in progress or due next; None (all objects) between cycles."""
        snapshot = self.tracker.snapshot if self.tracker else None
        if not snapshot:
            return None
        due = {n['check'] for n in snapshot['next']}
        return {o for n in snapshot['nodes'] if n['state'] == 'active' or n['check'] in due for o in n.get('objects', ())}

    def publish_closed(self, record):
        self.last_cycle = {k: record[k] for k in ('id', 'startedAt', 'durationS', 'result', 'endReason')}
        self.hub.publish({'type': 'cycle_closed', 'station': self.station['id'], **self.last_cycle,
                          'issues': record['issues']})

    def finish(self):
        """A non-looping recording ended: close the open cycle at the last frame."""
        closed = self.tracker.force_close('window_end')
        if closed:
            self.publish_closed(self.write(closed))

    def write(self, closed):
        started_at = datetime.datetime.fromtimestamp(self.source.wall_time(closed['start'])).astimezone()
        started_iso = started_at.isoformat(timespec='seconds')
        cycle_id = self.cycle_store.new_id(self.station['id'], started_iso)
        keyframes = self.save_keyframes(cycle_id, closed)
        record = cycles.build_record(
            closed['judgment'], station=self.station['id'], source=self.record_source(), recipe=self.recipe,
            binding=self.binding, started_at=started_iso, window={'start_s': closed['start'], 'end_s': closed['end']},
            end_reason=closed['reason'], cycle_id=cycle_id, development_trust=self.station.get('developmentTrust', ()),
            keyframes=keyframes, shift=stations.shift_of(self.station, started_at.strftime('%H:%M')),
            video_sha=self.station['source'].get('video'),
            extra={'runtime': {'device': self.settings['device'], 'engines': self.settings['engines'],
                               'engineSha256': self.engine_fingerprints,
                               'sampleIntervalS': self.settings['sampleIntervalS']}})
        return self.cycle_store.append(record)

    def save_keyframes(self, cycle_id, closed):
        """For every node with observations, the buffered frame nearest its first observation's middle."""
        if not self.ring:
            return {}
        by_id = {o['id']: o for o in closed['judgment']['observations']}
        folder = self.cycle_store.keyframe_dir(self.station['id'], cycle_id)
        saved = {}
        for node in closed['judgment']['nodes']:
            first = next((by_id[o] for o in node['observations'] if o in by_id), None)
            if first is None:
                continue
            mid = (first['start_s'] + first['end_s']) / 2
            t, data = min(self.ring, key=lambda item: abs(item[0] - mid))
            if abs(t - mid) > max(5.0, (first['end_s'] - first['start_s'])):
                continue
            key = f"{node['check']}@{node['target']}" if node.get('target') else node['check']
            name = f"{key.replace('@', '__')}.jpg"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
            saved[key] = {'file': name, 't': t}
        return saved


class LiveManager:
    """Runtimes by station for one service. Model loading happens in the runtime thread."""

    def __init__(self, cycle_store, configs, data_root, registry, root, atoms_loader, runtime_factory=None):
        self.cycle_store, self.configs, self.data_root = cycle_store, configs, data_root
        self.registry, self.root, self.atoms_loader = registry, root, atoms_loader
        self.runtimes, self.hubs, self.lock = {}, {}, threading.Lock()
        self.runtime_factory = runtime_factory or self.default_runtime

    def hub(self, station_id):
        with self.lock:
            return self.hubs.setdefault(station_id, EventHub())

    def default_runtime(self, station, recipe, binding, hub):
        from extract_video_facts import FrameFacts
        from prototype_sop.board.video_source import open_source
        from video_registry import file_sha256
        settings = stations.runtime(station)
        missing = [p for p in settings['engines'].values() if not (Path(self.root) / p).exists()]
        if missing:
            raise ValueError(f'找不到推理引擎文件：{missing}（在本机用 deploy/orin/export_engines.py 生成）')
        return StationRuntime(
            station, recipe, binding, self.atoms_loader(), hub=hub, cycle_store=self.cycle_store,
            source_factory=lambda: open_source(station, self.data_root, self.registry, self.root),
            facts_factory=lambda: FrameFacts(binding, settings['device'], settings['engines'], self.root),
            engine_fingerprints={m: file_sha256(Path(self.root) / p) for m, p in settings['engines'].items()})

    def start(self, station_id, by='system'):
        with self.lock:
            current = self.runtimes.get(station_id)
            if current and current.thread and current.thread.is_alive():
                raise ValueError('该工位的实时识别已在运行')
        station = stations.load(station_id, self.configs)
        problems = stations.errors(station, self.configs)
        if problems:
            raise ValueError('；'.join(problems))
        if station['cycle']['mode'] == 'kernel_complete' and not station['cycle'].get('idleTimeoutS'):
            raise ValueError('按末步完成切分时必须配置 cycle.idleTimeoutS，否则未完成的轮永远不会结束')
        recipe, binding = stations.published(station, self.configs)
        runtime = self.runtime_factory(station, recipe, binding, self.hub(station_id))
        with self.lock:
            self.runtimes[station_id] = runtime
        self.cycle_store.add_deployment(station_id, 'runtime_start', station['deploy'], by,
                                        f"source={station['source']['kind']}")
        runtime.start()
        return runtime.status()

    def stop(self, station_id):
        with self.lock:
            runtime = self.runtimes.pop(station_id, None)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        runtime.stop()
        return {'state': 'stopped'}

    def reload(self, station_id):
        with self.lock:
            running = station_id in self.runtimes
        if running:
            self.stop(station_id)
            self.start(station_id, 'deploy')

    def request(self, station_id, action):
        with self.lock:
            runtime = self.runtimes.get(station_id)
        if runtime is None:
            raise ValueError('该工位没有在运行实时识别')
        runtime.request(action)
        return runtime.status()

    def status(self, station_id):
        with self.lock:
            runtime = self.runtimes.get(station_id)
        return runtime.status() if runtime else {'state': 'stopped'}

    def stop_all(self):
        for station_id in list(self.runtimes):
            self.stop(station_id)
