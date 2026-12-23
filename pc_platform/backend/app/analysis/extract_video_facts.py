"""One sequential pass over a video: every model of a station binding, sampled at a fixed interval.

Detectors and keypoint models run at the sample times; MediaPipe hands sees
every frame in range so tracking stays continuous. Each model writes the
facts file the binding names (detections.jsonl, wrench_heads.jsonl,
pen_keypoints.jsonl, hands.jsonl), and metadata.json records the video and
model fingerprints so a facts cache can be reused only for identical inputs.
Model weights must match the fingerprints in the binding.
"""
import argparse
import hashlib
import json
from pathlib import Path

import cv2

import app.configs as sop_configs
from app.dataset.object_detection_postprocess import suppress_pen_fragments
from app.project_config import ROOT
from app.video.video_registry import file_sha256

# step name: (function, record key for what it removed — same key as the other detection outputs)
POSTPROCESS = {'suppress_pen_fragments': (suppress_pen_fragments, 'removed_pen_fragments')}


def facts_fingerprint(video_sha, binding, interval):
    """What a facts file set depends on: the recording, each model and its settings, and the sampling."""
    models = {m: {k: spec.get(k) for k in ('kind', 'sha256', 'implementation', 'predict', 'postprocess')}
              for m, spec in binding['models'].items()}
    payload = {'video': video_sha, 'models': models, 'interval_s': round(float(interval), 6)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def load_models(binding, device='cpu', engines=None, root=ROOT):
    """Loaded models by binding id. `engines` maps a model to an exported engine (e.g. TensorRT on an
    edge box) used instead of the fingerprinted weights; the engine file is the caller's to record."""
    from ultralytics import YOLO
    engines = engines or {}
    loaded = {}
    for name, spec in binding['models'].items():
        if spec['kind'] == 'hands':
            from app.utils import HandProcessor
            loaded[name] = HandProcessor()
            continue
        if name in engines:
            loaded[name] = YOLO(str(Path(root) / engines[name]), task='pose' if spec['kind'] == 'keypoints'
                                else 'detect')
            continue
        weights = Path(root) / spec['weights']
        if spec.get('sha256') and file_sha256(weights) != spec['sha256']:
            raise ValueError(f'模型 {name} 的权重与工位绑定登记的指纹不一致')
        loaded[name] = YOLO(str(weights))
    return loaded


def detector_record(model, spec, frame, sample_t, t, device='cpu'):
    p = spec.get('predict', {})
    pred = model.predict(frame, device=device, imgsz=p.get('imgsz', 640), conf=p.get('conf', 0.25),
                         iou=p.get('iou', 0.7), max_det=p.get('maxDet', 300), verbose=False)[0]
    predictions = [{'class_id': int(b.cls.item()), 'class_name': pred.names[int(b.cls.item())],
                    'confidence': float(b.conf.item()), 'bbox_xyxy': b.xyxy[0].tolist()} for b in pred.boxes]
    record = {'source_time_s': sample_t, 'frame_time_s': round(t, 6)}
    for step in spec.get('postprocess', []):
        function, key = POSTPROCESS[step]
        predictions, removed = function(predictions)
        record[key] = removed
    record['predictions'] = predictions
    return record


def hands_record(sample_t, results):
    return {'source_time_s': sample_t, 'hands': [
        {'mediapipe_label': h.classification[0].label, 'score': h.classification[0].score,
         'landmarks': [[p.x, p.y] for p in lm.landmark]}
        for lm, h in zip(results.multi_hand_landmarks or [], results.multi_handedness or [])]}


class FrameFacts:
    """Every model of a binding on one frame: the per-frame step shared by offline extraction and the live runtime."""

    def __init__(self, binding, device='cpu', engines=None, root=ROOT, models=None):
        self.binding, self.device = binding, device
        self.models = models if models is not None else load_models(binding, device, engines, root)
        self.hands_models = [m for m, spec in binding['models'].items() if spec['kind'] == 'hands']

    def track_hands(self, frame):
        """MediaPipe on this frame (it tracks across frames, so offline extraction feeds it every frame)."""
        return {m: self.models[m].process_frame(frame) for m in self.hands_models}

    def sample(self, frame, sample_t, t, hand_results=None):
        """{model: facts record} at one sample time."""
        from app.training.train_pen_keypoints import to_record
        hand_results = self.track_hands(frame) if hand_results is None else hand_results
        records = {}
        for name, spec in self.binding['models'].items():
            if spec['kind'] == 'detector':
                records[name] = detector_record(self.models[name], spec, frame, sample_t, t, self.device)
            elif spec['kind'] == 'keypoints':
                p = spec.get('predict', {})
                records[name] = to_record(sample_t, self.models[name].predict(
                    frame, device=self.device, conf=p.get('conf', 0.25), verbose=False)[0])
            else:
                records[name] = hands_record(sample_t, hand_results[name])
        return records

    def close(self):
        for m in self.hands_models:
            self.models[m].close()


def extract(video, binding, start_s, end_s, interval, output, progress=None):
    facts = FrameFacts(binding)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        facts.close()
        raise ValueError(f'无法打开视频: {video}')
    files = {m: (output / spec['factsFile']).open('w', encoding='utf-8', newline='\n')
             for m, spec in binding['models'].items()}
    next_t, count, previous = start_s, 0, -1.0
    failed = False
    try:
        while cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t < start_s - 0.5:
                continue
            if t >= end_s:
                break
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            hand_results = facts.track_hands(frame)
            if t < next_t - 1e-6:
                continue
            sample_t = round(next_t, 3)
            for name, record in facts.sample(frame, sample_t, t, hand_results).items():
                files[name].write(json.dumps(record) + '\n')
            count += 1
            next_t = start_s + count * interval
            if progress:
                progress(sample_t)
    except BaseException:
        failed = True
        raise
    finally:
        cap.release()
        # 先关文件句柄，再关模型；模型关闭异常不能覆盖真正的提取错误，也不能让文件句柄泄漏
        try:
            for handle in files.values():
                handle.close()
        finally:
            try:
                facts.close()
            except Exception:
                if not failed:
                    raise
    video_sha = file_sha256(video)
    meta = {'schemaVersion': 'sop.facts.v1', 'fingerprint': facts_fingerprint(video_sha, binding, interval),
            'videoSha256': video_sha, 'video': str(Path(video).resolve()), 'start_s': start_s, 'end_s': end_s,
            'interval_s': interval, 'samples': count, 'bindingId': binding['id'], 'bindingVersion': binding['version'],
            'models': {m: {k: spec.get(k) for k in ('kind', 'weights', 'sha256', 'implementation', 'factsFile',
                                                     'predict', 'postprocess')}
                       for m, spec in binding['models'].items()},
            'readMode': 'sequential'}
    (output / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                                          newline='\n')
    return count


def main():
    parser = argparse.ArgumentParser(description='按工位绑定的模型清单，按固定间隔提取画面信息（检测、关键点、手部）')
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    parser.add_argument('--binding', type=Path, help='工位绑定文件（默认油箱40工位的最新版本）')
    parser.add_argument('--start', type=float, required=True)
    parser.add_argument('--end', type=float, required=True)
    parser.add_argument('--interval', type=float, default=0.1)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('输出目录必须为空')
    args.output.mkdir(parents=True, exist_ok=True)
    try:
        binding = (json.loads(args.binding.read_text(encoding='utf-8')) if args.binding
                   else sop_configs.load('bindings', 'oil-tank-station40-reference'))
        count = extract(args.video, binding, args.start, args.end, args.interval, args.output)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f'{count} 个采样点：{args.output.resolve()}')


if __name__ == '__main__':
    main()
