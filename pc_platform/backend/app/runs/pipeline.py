"""A platform run: published snapshot → preview → facts (cached) → recognition → kernel judgment.

Manual confirmations are append-only evidence; adding or revoking one only
re-runs the judgment. Recognition is recognition_engine, judgment is
sop_kernel through sop_run_view; this module only orchestrates and stores.
"""
import argparse
import json
import time
from pathlib import Path

import cv2

import app.configs as sop_configs
from app.analysis.extract_video_facts import extract, facts_fingerprint
from app.project_config import ROOT
from app.storage import Store, read_jsonl, write_json
from app.recognition.recognition_engine import build_frames, load_facts, recognition_errors, recognize, recognized_checks
from app.recognition.recognition_primitives import identities
from app.kernel import recipe_errors
from app.analysis.sop_run_view import EPS, banner_segments, build_run, crop_box, final_summary, node_boxes, timeline
from app.video.video_registry import REGISTRY, file_sha256, find, source_for, training_lineage, video_file

# Why a confirmation was needed (after Ultralytics' advice to classify operator corrections), so
# reviews show whether to fix the model, the rule, the mapping or the camera, or whether the assembly was wrong.
CAUSES = {'confirmOnly': '识别没错，只是确认', 'model': '模型认错或漏认', 'rule': '识别规则不合适',
          'mapping': '对象或位置对应错', 'camera': '画面问题（遮挡、模糊、出画）', 'assembly': '装配确实有问题'}
DECISIONS = {'accepted', 'extra', 'duplicate', 'rework', 'wrong_order', 'review', 'candidate', 'unmatched',
             'unbound_target', 'observed', 'rejected', 'outside'}


def atoms(run=None):
    """The actions a run's recipe uses, as fixed when it was created; the project library for older runs."""
    if run is not None and run.get('atoms'):
        return run['atoms']
    return sop_configs.load_library()['atoms']


def video_meta(path):
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {path}')
    try:
        fps, frames = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
        return {'fps': fps, 'durationS': frames / fps if fps else 0.0,
                'width': int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), 'height': int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))}
    finally:
        cap.release()


def create_run(store, recipe_id, recipe_version, binding_id, binding_version, video_sha, start_s, end_s,
               development_trust=(), cycle_start_observed=True, interval=0.1, registry=REGISTRY,
               configs=sop_configs.CONFIG_ROOT):
    """Validate the request against published versions and the video registry, then queue a run."""
    recipe = sop_configs.load('recipes', recipe_id, recipe_version, configs)
    binding = sop_configs.load('bindings', binding_id, binding_version, configs)
    return queue_run(store, recipe, binding, video_sha, start_s, end_s, development_trust, cycle_start_observed,
                     interval, registry, library=sop_configs.load_library(configs)['atoms'])


def create_shadow_run(store, recipe, binding, label, basis, video_sha, start_s, end_s, development_trust=(),
                      cycle_start_observed=True, interval=0.1, registry=REGISTRY):
    """A run of unpublished configs (a draft) for comparison only: never confirmed, never a result of record."""
    if not label:
        raise ValueError('影子运行需要说明候选配置是什么')
    return queue_run(store, recipe, binding, video_sha, start_s, end_s, development_trust, cycle_start_observed,
                     interval, registry, shadow={'label': label, 'basis': basis})


def queue_run(store, recipe, binding, video_sha, start_s, end_s, development_trust=(), cycle_start_observed=True,
              interval=0.1, registry=REGISTRY, shadow=None, library=None):
    if binding.get('recipeId') != recipe['id']:
        raise ValueError('工位绑定不属于该工艺')
    library = library if library is not None else atoms()
    errors = recipe_errors(recipe, binding, library) + recognition_errors(recipe, binding)[0]
    if errors:
        raise ValueError('；'.join(errors))
    source = source_for(video_sha, binding, registry)
    entry = find(video_sha, registry)
    path = video_file(entry)
    if not path.is_file():
        raise ValueError('登记的录像文件不存在')
    meta = video_meta(path)
    start_s, end_s = float(start_s), float(end_s)
    if not (0 <= start_s < end_s <= meta['durationS'] + 1e-6):
        raise ValueError(f'时间窗须在 0～{meta["durationS"]:.1f} 秒内，且开始早于结束')
    unknown = sorted(set(development_trust) - {c['id'] for c in recognized_checks(recipe)})
    if unknown:
        raise ValueError(f'开发信任只能用于有识别配置的检查项：{unknown}')
    return store.create_run({
        'schemaVersion': 'app.video.v1', 'status': 'queued', 'stage': None, 'progress': 0.0, 'error': None,
        'recipe': recipe, 'binding': binding,
        'video': {'sha256': video_sha, 'path': entry['path'], 'source': source, 'purpose': entry.get('purpose'), **meta},
        'window': {'start_s': start_s, 'end_s': end_s}, 'intervalS': interval,
        'cycleStartObserved': bool(cycle_start_observed), 'developmentTrust': sorted(set(development_trust)),
        'trainingLineage': training_lineage(video_sha, binding), 'factsDir': None, 'result': None,
        'atoms': {c['atom']: library[c['atom']] for card in recipe['cards'] for c in card['checks']}}
        | ({'shadow': shadow} if shadow else {}))


class Progress:
    """Writes stage progress to run.json at most once a second."""

    def __init__(self, store, run_id, stage, start, end):
        self.store, self.run_id, self.start, self.end, self.last = store, run_id, start, end, 0.0
        store.update_run(run_id, stage=stage, progress=0.0)

    def __call__(self, t):
        now = time.monotonic()
        if now - self.last >= 1:
            self.last = now
            span = max(self.end - self.start, 1e-6)
            self.store.update_run(self.run_id, progress=round(min(max((t - self.start) / span, 0), 1), 3))


def ensure_preview(store, run, progress):
    """A VP8 WebM copy of the recording for the browser (the original is HEVC); frame-for-frame, same fps."""
    target = store.preview_path(run['video']['sha256'])
    if target.exists():
        return target
    cap = cv2.VideoCapture(str(video_file(run['video'])))
    fps = cap.get(cv2.CAP_PROP_FPS)
    size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    tmp = target.with_name(target.stem + '.tmp.webm')
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*'VP80'), fps, size)
    try:
        index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            writer.write(frame)
            index += 1
            progress(index / fps)
    finally:
        cap.release()
        writer.release()
    tmp.replace(target)
    return target


def ensure_facts(store, run, progress, extractor=extract):
    video_sha, window = run['video']['sha256'], run['window']
    fingerprint = facts_fingerprint(video_sha, run['binding'], run['intervalS'])
    found = store.find_facts(fingerprint, window['start_s'], window['end_s'])
    if found is not None:
        return found
    folder = store.new_facts_dir(video_sha, window['start_s'], window['end_s'])
    try:
        extractor(video_file(run['video']), run['binding'], window['start_s'], window['end_s'], run['intervalS'],
                  folder, progress)
    except BaseException:
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        raise
    return folder


def run_spec(run):
    return {'start_s': run['window']['start_s'], 'end_s': run['window']['end_s'],
            'cycleStartObserved': run['cycleStartObserved']}


def capture_keyframes(video, times, folder, boxes_by_id):
    """Save a crop around the step's objects at each observation's middle, reading the video once."""
    wanted = sorted(times.items(), key=lambda x: x[1])
    cap = cv2.VideoCapture(str(video))
    previous = -1.0
    try:
        while wanted and cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t < previous - 1e-6:
                raise ValueError('视频时间戳倒退')
            previous = t
            if t + 1e-6 < wanted[0][1]:
                continue
            ok, image = cap.retrieve()
            if not ok:
                raise ValueError('读帧失败')
            while wanted and t + 1e-6 >= wanted[0][1]:
                oid, _ = wanted.pop(0)
                h, w = image.shape[:2]
                region = crop_box(boxes_by_id.get(oid, []), (w, h), 16 / 9) or (0, 0, w, h)
                crop = image[region[1]:region[3], region[0]:region[2]]
                for b in boxes_by_id.get(oid, []):
                    cv2.rectangle(crop, (int(b[0] - region[0]), int(b[1] - region[1])),
                                  (int(b[2] - region[0]), int(b[3] - region[1])), (0, 214, 255), 2)
                cv2.imencode('.jpg', crop)[1].tofile(str(folder / f'{oid}.jpg'))
    finally:
        cap.release()


def overlays(view, frames):
    """Per sampled frame inside a recognition observation: the boxes its node's recognition used."""
    names, targets = view['objectNames'], view['targetNames']
    spans = [(o['start_s'], o['end_s'], view['nodes'].index(node))
             for o in view['observations'] for node in view['nodes']
             if view['step'].get(o['id']) == node['check'] and o['status'] != 'manual']
    result = []
    for frame in frames:
        shown = {}
        for start, end, index in spans:
            if start <= frame.time_s < end and str(index) not in shown:
                node = view['nodes'][index]
                named = {}
                for obj in node['objects']:
                    if obj in view['identity']:
                        named.update(identities(frame, obj, view['identity'][obj]))
                shown[str(index)] = [{'label': targets.get(named.get(tuple(b)), names.get(obj, obj)),
                                      'box': [round(v, 1) for v in b]} for obj, b in node_boxes(node, frame)]
                if node.get('showPen'):
                    carrier = next(o for o in node['objects'] if frame.objects[o].get('keypoints'))
                    predicted, pen = frame.keypoint(carrier)
                    if predicted and pen is not None:
                        shown[f'{index}:pen'] = {'tip': pen['tip'][:2], 'hidden': pen['cls'] == 1}
        if shown:
            result.append({'t': frame.time_s, 'nodes': shown})
    return result


def recognize_run(store, run_id):
    run = store.read_run(run_id)
    folder = store.run_dir(run_id)
    binding, recipe = run['binding'], run['recipe']
    size = (run['video']['width'], run['video']['height'])
    frames = build_frames(load_facts(ROOT / run['factsDir'], binding), binding, size, run['window']['start_s'],
                          run['window']['end_s'])
    observations, per_frame = recognize(frames, recipe, binding, run['developmentTrust'], run['video']['source'])
    write_json(folder / 'frame_states.json', encode_states(per_frame))
    (folder / 'observations.jsonl').write_text(''.join(json.dumps(o, ensure_ascii=False) + '\n' for o in observations),
                                               encoding='utf-8', newline='\n')
    # Completions the standard sequence left out: shown to people, never judged.
    (folder / 'hints.jsonl').write_text(''.join(json.dumps(o, ensure_ascii=False) + '\n' for o in per_frame['hints']),
                                        encoding='utf-8', newline='\n')
    view = build_run(run_spec(run), recipe, binding, atoms(run), observations, run['video']['source'])
    write_json(folder / 'overlays.json', overlays(view, frames))
    by_time = {f.time_s: f for f in frames}
    times = sorted(by_time)
    mids, boxes = {}, {}
    for o in view['observations']:
        node = next((n for n in view['nodes'] if n['check'] == view['step'].get(o['id'])), None)
        if node is None:
            continue
        mids[o['id']] = (o['start_s'] + o['end_s']) / 2
        nearest = min(times, key=lambda t: abs(t - mids[o['id']]), default=None)
        boxes[o['id']] = [b for _, b in node_boxes(node, by_time.get(nearest))]
    capture_keyframes(video_file(run['video']), mids, folder / 'keyframes', boxes)


STATE_CODES = {True: '1', False: '0', None: '?'}


def encode_states(per_frame):
    """Each recognized check's per-frame condition state as one string ('1' true, '0' false, '?' unknown)."""
    return {'times': per_frame['times'],
            'states': {check: ''.join(STATE_CODES[s] for s in states) for check, states in per_frame['states'].items()}}


def active_confirmations(records):
    revoked = {r['revokes'] for r in records if r.get('type') == 'revoke'}
    return [r for r in records if r.get('type') == 'confirm' and r['n'] not in revoked]


def confirmation_observation(run, record):
    check = next(c for card in run['recipe']['cards'] for c in card['checks'] if c['id'] == record['check'])
    targets = run['binding']['roles'][check['targets']]
    target = record.get('target') or (targets[0] if len(targets) == 1 else None)
    counted = check['requirement']['type'] == 'count' and record['completed']
    return {'id': f"manual-{record['n']}", 'check': check['id'], 'source': run['video']['source'],
            'start_s': record['start_s'], 'end_s': record['end_s'], 'action': check['atom'],
            'subject': check['subject'], 'target': target, 'targetOptions': [] if target else list(targets),
            'trusted': True, 'idle': False, 'status': 'manual', 'confidence': None, 'completed': record['completed'],
            'units': check['requirement']['count'] if counted else None,
            'provider': f"人工确认 · {record['by']}", 'note': record.get('note', '')}


def recognition_judgment(store, run_id):
    """The kernel's judgment of recognition alone (no manual confirmations), for comparing runs.

    Per node: final state and when it first showed as done.
    """
    run = store.read_run(run_id)
    view = build_run(run_spec(run), run['recipe'], run['binding'], atoms(run),
                     read_jsonl(store.run_dir(run_id) / 'observations.jsonl'), run['video']['source'])
    summary = final_summary(view)
    done_at = {}
    for snapshot in timeline(view):
        for i, state in enumerate(snapshot['states']):
            if state == 'done':
                done_at.setdefault(i, snapshot['t'])
    return {'status': summary['status'],
            'nodes': [{'check': n['check'], 'target': n['target'], 'name': n['name'], 'state': n['state'],
                       'kernelStatus': n['kernelStatus']['status'], 'completedAt': done_at.get(i)}
                      for i, n in enumerate(summary['nodes'])],
            'issues': [{k: i.get(k) for k in ('type', 'label', 'message')} for i in summary['issues']]}


def rejudge(store, run_id):
    """Recognition observations + active confirmations → kernel judgment for the replay page."""
    run = store.read_run(run_id)
    folder = store.run_dir(run_id)
    records = store.confirmations(run_id)
    manual = [confirmation_observation(run, r) for r in active_confirmations(records)]
    observations = read_jsonl(folder / 'observations.jsonl') + manual
    view = build_run(run_spec(run), run['recipe'], run['binding'], atoms(run), observations, run['video']['source'])
    summary = final_summary(view)
    decisions = {e['id']: e for e in summary.pop('log')}
    judgment = {
        'runId': run_id, 'status': summary['status'], 'snapshot': summary['snapshot'],
        'nodes': [{**{k: n.get(k) for k in ('check', 'target', 'name', 'banner', 'objects', 'showPen')},
                   'final': f, 'evidenceSources': view['checks'][n['check']].get('evidenceSources', []),
                   'requirement': view['checks'][n['check']]['requirement'],
                   'targets': run['binding']['roles'][view['checks'][n['check']]['targets']],
                   'observations': [o['id'] for o in view['observations'] if view['step'].get(o['id']) == n['check']
                                    and (n.get('target') is None or o['target'] == n['target'])]}
                  for n, f in zip(view['nodes'], summary['nodes'])],
        'observations': [{**{k: o.get(k) for k in ('id', 'check', 'start_s', 'end_s', 'target', 'targetOptions',
                                                       'trusted', 'status', 'completed', 'units', 'provider', 'note')},
                          'decision': decisions.get(o['id'], {}).get('decision'),
                          'message': decisions.get(o['id'], {}).get('message'),
                          'keyframe': (folder / 'keyframes' / f"{o['id']}.jpg").exists()}
                         for o in view['observations']],
        'timeline': timeline(view), 'segments': banner_segments(view),
        'issues': summary['issues'], 'rework': summary['rework'], 'uncertain': summary['uncertain'],
        'confirmations': records, 'causes': CAUSES, 'targetNames': view['targetNames'], 'window': run['window']}
    write_json(folder / 'judgment.json', judgment)
    store.update_run(run_id, result={'status': summary['status'],
                                     'done': sum(n['state'] == 'done' for n in summary['nodes']),
                                     'nodes': len(summary['nodes'])})
    return judgment


def execute(store, run_id, extractor=extract):
    """Run every stage; a failure is recorded on the run and can be retried."""
    run = store.update_run(run_id, status='running', error=None)
    try:
        window = run['window']
        ensure_preview(store, run, Progress(store, run_id, 'preview', 0, run['video']['durationS']))
        facts = ensure_facts(store, run, Progress(store, run_id, 'facts', window['start_s'], window['end_s']),
                             extractor)
        store.update_run(run_id, factsDir=facts.relative_to(ROOT).as_posix() if facts.is_relative_to(ROOT)
                         else str(facts))
        Progress(store, run_id, 'recognize', 0, 1)
        recognize_run(store, run_id)
        Progress(store, run_id, 'judge', 0, 1)
        rejudge(store, run_id)
        return store.update_run(run_id, status='done', stage=None, progress=1.0)
    except Exception as error:   # recorded for the page; the worker keeps serving other runs
        store.update_run(run_id, status='failed', error=f'{type(error).__name__}: {error}')
        raise


def add_confirmation(store, run_id, check_id, start_s, end_s, completed, by, target=None, note='', cause=None):
    run = store.read_run(run_id)
    if run.get('shadow'):
        raise ValueError('影子运行只用于版本对比，不能人工确认')
    if run['status'] != 'done':
        raise ValueError('运行完成后才能人工确认')
    check = next((c for card in run['recipe']['cards'] for c in card['checks'] if c['id'] == check_id), None)
    if check is None:
        raise ValueError('工艺中没有该检查项')
    targets = run['binding']['roles'][check['targets']]
    names = '、'.join(run['binding'].get('targetNames', {}).get(t, t) for t in targets)
    if target is not None and target not in targets:
        raise ValueError(f'目标 {target} 不属于该检查项（可选：{names}）')
    if target is None and len(targets) > 1 and check['requirement']['type'] == 'coverage':
        raise ValueError(f'该检查项有多个位置，请选择具体目标：{names}')
    start_s, end_s = float(start_s), float(end_s)
    window = run['window']
    if not (window['start_s'] - EPS <= start_s < end_s <= window['end_s'] + EPS):
        raise ValueError('确认的时间段须在本轮时间窗内，且开始早于结束')
    if type(completed) is not bool or not str(by).strip():
        raise ValueError('需要填写结论与确认人')
    if cause is not None and cause not in CAUSES:
        raise ValueError(f'原因须是：{"、".join(CAUSES.values())}')
    record = store.append_confirmation(run_id, {'type': 'confirm', 'check': check_id, 'target': target,
                                                'start_s': start_s, 'end_s': end_s, 'completed': completed,
                                                'by': str(by).strip(), 'note': note}
                                       | ({'cause': cause} if cause else {}))
    return record, rejudge(store, run_id)


def revoke_confirmation(store, run_id, n, by, reason=''):
    records = store.confirmations(run_id)
    if not any(r.get('type') == 'confirm' and r['n'] == n for r in records):
        raise ValueError(f'没有第 {n} 条人工确认')
    if any(r.get('type') == 'revoke' and r['revokes'] == n for r in records):
        raise ValueError(f'第 {n} 条人工确认已撤销')
    if not str(by).strip():
        raise ValueError('需要填写撤销人')
    record = store.append_confirmation(run_id, {'type': 'revoke', 'revokes': n, 'by': str(by).strip(),
                                                'note': reason})
    return record, rejudge(store, run_id)


def register_facts(store, facts_dir, binding, video, note):
    """Register an existing facts directory (extracted with this binding's models) as a cache entry."""
    facts_dir = Path(facts_dir)
    old = json.loads((facts_dir / 'metadata.json').read_text(encoding='utf-8'))
    video_sha = file_sha256(video)
    files = [spec['factsFile'] for spec in binding['models'].values()]
    missing = [f for f in files if not (facts_dir / f).exists()]
    if missing:
        raise ValueError(f'画面信息目录缺少 {missing}')
    meta = {'schemaVersion': 'sop.facts.v1', 'fingerprint': facts_fingerprint(video_sha, binding, old['interval_s']),
            'videoSha256': video_sha, 'video': str(Path(video).resolve()), 'start_s': old['start_s'],
            'end_s': old['end_s'], 'interval_s': old['interval_s'], 'samples': old['samples'],
            'bindingId': binding['id'], 'bindingVersion': binding['version'],
            'models': {m: {k: spec.get(k) for k in ('kind', 'weights', 'sha256', 'implementation', 'factsFile',
                                                     'predict', 'postprocess')} for m, spec in binding['models'].items()},
            'registeredFrom': str(facts_dir), 'note': note}
    return store.register_facts(facts_dir, meta, files)


def main():
    parser = argparse.ArgumentParser(description='平台运行：登记已有画面信息缓存，或在命令行执行一轮')
    sub = parser.add_subparsers(dest='command', required=True)
    r = sub.add_parser('register-facts', help='把已提取的画面信息登记为缓存（须是同一工位绑定的模型提取的）')
    r.add_argument('--facts', type=Path, required=True)
    r.add_argument('--binding-id', default='oil-tank-station40-reference')
    r.add_argument('--binding-version', type=int)
    r.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4')
    r.add_argument('--note', required=True)
    args = parser.parse_args()
    store = Store()
    binding = sop_configs.load('bindings', args.binding_id, args.binding_version)
    folder = register_facts(store, args.facts, binding, args.video, args.note)
    print(f'已登记：{folder}')


if __name__ == '__main__':
    main()
