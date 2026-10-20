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

import sop_configs
from object_detection_postprocess import suppress_pen_fragments
from project_config import ROOT
from video_registry import file_sha256

# step name: (function, record key for what it removed — same key as the other detection outputs)
POSTPROCESS = {'suppress_pen_fragments': (suppress_pen_fragments, 'removed_pen_fragments')}


def facts_fingerprint(video_sha, binding, interval):
    """What a facts file set depends on: the recording, each model and its settings, and the sampling."""
    models = {m: {k: spec.get(k) for k in ('kind', 'sha256', 'implementation', 'predict', 'postprocess')}
              for m, spec in binding['models'].items()}
    payload = {'video': video_sha, 'models': models, 'interval_s': round(float(interval), 6)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def load_models(binding):
    from ultralytics import YOLO
    loaded = {}
    for name, spec in binding['models'].items():
        if spec['kind'] == 'hands':
            from utils import HandProcessor
            loaded[name] = HandProcessor()
            continue
        weights = ROOT / spec['weights']
        if spec.get('sha256') and file_sha256(weights) != spec['sha256']:
            raise ValueError(f'模型 {name} 的权重与工位绑定登记的指纹不一致')
        loaded[name] = YOLO(str(weights))
    return loaded


def detector_record(model, spec, frame, sample_t, t):
    p = spec.get('predict', {})
    pred = model.predict(frame, device='cpu', imgsz=p.get('imgsz', 640), conf=p.get('conf', 0.25),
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


def extract(video, binding, start_s, end_s, interval, output, progress=None):
    from train_pen_keypoints import to_record
    models = load_models(binding)
    hands_models = [m for m, spec in binding['models'].items() if spec['kind'] == 'hands']
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    files = {m: (output / spec['factsFile']).open('w', encoding='utf-8', newline='\n')
             for m, spec in binding['models'].items()}
    next_t, count, previous = start_s, 0, -1.0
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
            hand_results = {m: models[m].process_frame(frame) for m in hands_models}
            if t < next_t - 1e-6:
                continue
            sample_t = round(next_t, 3)
            for name, spec in binding['models'].items():
                if spec['kind'] == 'detector':
                    record = detector_record(models[name], spec, frame, sample_t, t)
                elif spec['kind'] == 'keypoints':
                    p = spec.get('predict', {})
                    record = to_record(sample_t, models[name].predict(frame, device='cpu', conf=p.get('conf', 0.25),
                                                                      verbose=False)[0])
                else:
                    results = hand_results[name]
                    record = {'source_time_s': sample_t, 'hands': [
                        {'mediapipe_label': h.classification[0].label, 'score': h.classification[0].score,
                         'landmarks': [[p.x, p.y] for p in lm.landmark]}
                        for lm, h in zip(results.multi_hand_landmarks or [], results.multi_handedness or [])]}
                files[name].write(json.dumps(record) + '\n')
            count += 1
            next_t = start_s + count * interval
            if progress:
                progress(sample_t)
    finally:
        cap.release()
        for m in hands_models:
            models[m].close()
        for handle in files.values():
            handle.close()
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
