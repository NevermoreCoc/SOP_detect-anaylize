"""Recipe-driven recognition: video facts + recipe + station binding → kernel observations.

Each recipe check may declare `recognition` (frame conditions over logical
objects, timing, target rule, evidence level); the station binding maps the
logical objects to detector classes, names the models and their facts files,
and holds identity rules and default thresholds. Observations carry the
check's own action, subject and target role, so no label integers or
adapters are involved. Judgment stays in sop_kernel.
"""
import argparse
import hashlib
import json
from pathlib import Path

from app.recognition.hand_facts import frame_hands, hand_facts
from app.project_config import ROOT
from app.recognition.recognition_primitives import (Frame, contact, hand_motion, held, hold_occluded, identities, in_region, link,
                                    not_held, not_seen, occluded, picked_up, put_down, refine_runs, runs, seen, vote)
from app.recognition.sequence_alignment import align

PRIMITIVES_PATH = ROOT / 'config/recognition/primitives.v1.json'
CONDITIONS = ('held', 'notHeld', 'contact', 'inRegion', 'pickedUp', 'putDown', 'handMotion', 'seen', 'notSeen')
COMPLETION_AT = ('end', 'start')


def load_primitives():
    return json.loads(PRIMITIVES_PATH.read_text(encoding='utf-8'))


def recognized_checks(recipe):
    return [c for card in recipe['cards'] for c in card['checks'] if c.get('recognition')]


def condition_objects(condition):
    kind, params = next(iter(condition.items()))
    if kind == 'held':
        return list(params.get('anyOf', [])) + list(params.get('allOf', []))
    if kind in ('notHeld', 'seen', 'notSeen'):
        return list(params['objects'])
    if kind == 'contact':
        return list(params['from']) + list(params['to'])
    if kind in ('pickedUp', 'putDown'):
        return list(params['objects'])
    if kind == 'handMotion':
        return list(params['near'])
    return [params['subject'], params['region']['of']]


def standard_sequence(recipe):
    """The recipe's standard order of completions (check ids), or [] when it has none."""
    return list((recipe.get('standardSequence') or {}).get('checks') or [])


def recognition_fingerprint(check, binding, recipe=None):
    """Identity of what an acceptance record vouches for: the check's recognition and the models it uses.

    A check in the recipe's standard sequence also depends on that sequence,
    because alignment decides which of its completions are kept.
    """
    recognition = {k: v for k, v in check['recognition'].items() if k not in ('evidenceLevel', 'acceptance', 'note')}
    objects = sorted({o for cond in recognition.get('frame', []) for o in condition_objects(cond)})
    models = sorted({binding['objects'][o]['model'] for o in objects if o in binding.get('objects', {})} |
                    {binding['objects'][o]['keypoints'] for o in objects
                     if binding.get('objects', {}).get(o, {}).get('keypoints')})
    payload = {'recognition': recognition, 'objects': {o: binding.get('objects', {}).get(o) for o in objects},
               'models': {m: binding['models'].get(m, {}).get('sha256') for m in models},
               'defaults': binding.get('recognitionDefaults', {})}
    sequence = standard_sequence(recipe or {})
    if check['id'] in sequence:
        payload['standardSequence'] = sequence
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def recognition_errors(recipe, binding, primitives=None, model_classes=None):
    """(errors, warnings) for the recognition parts of a recipe + binding.

    model_classes: optional {model id: [class names]} read from the weights,
    to check that bound classes exist in the model's vocabulary.
    """
    primitives = primitives or load_primitives()
    errors, warnings = [], []
    checks = recognized_checks(recipe)
    if not checks:
        return errors, warnings
    declared = recipe.get('objects', {})
    bound = binding.get('objects', {})
    models = binding.get('models', {})
    defaults = binding.get('recognitionDefaults', {})
    if not isinstance(defaults.get('maxGripDistanceRatio'), (int, float)) or defaults.get('factsClock') not in models:
        errors.append('工位绑定 recognitionDefaults 需要 maxGripDistanceRatio 与作为时钟的检测模型 factsClock')
    if 'handPoseFilter' in defaults and type(defaults['handPoseFilter']) is not bool:
        errors.append('工位绑定 recognitionDefaults.handPoseFilter 必须为 true／false')
    for name, spec in bound.items():
        if spec.get('model') not in models:
            errors.append(f'绑定对象 {name} 引用了未登记的模型 {spec.get("model")}')
        elif model_classes and spec['model'] in model_classes:
            missing = [c for c in spec['classes'] if c not in model_classes[spec['model']]]
            if missing:
                errors.append(f'绑定对象 {name} 的类别 {missing} 不在模型 {spec["model"]} 的类别表中')
        if spec.get('instances', 'single') not in primitives['objectInstances']:
            errors.append(f'绑定对象 {name} 的 instances 无效')
        if spec.get('keypoints') and models.get(spec['keypoints'], {}).get('kind') != 'keypoints':
            errors.append(f'绑定对象 {name} 的关键点模型 {spec["keypoints"]} 未登记')
    for obj, rule in binding.get('identity', {}).items():
        targets = {t for ts in binding.get('roles', {}).values() for t in ts}
        named = [rule.get('target')] if rule.get('rule') == 'single' else [rule.get('nearer'), rule.get('farther')]
        if rule.get('rule') not in primitives['identityRules'] or any(t not in targets for t in named):
            errors.append(f'对象 {obj} 的身份规则无效或指向未绑定的目标')
        if rule.get('rule') == 'nearer_to' and rule.get('reference') not in bound:
            errors.append(f'对象 {obj} 的身份参照物 {rule.get("reference")} 未在工位绑定中映射')
    groups = recipe.get('recognitionGroups', {})
    members = {}
    seen = {}
    params = primitives['check']
    for c in checks:
        r, cid = c['recognition'], c['id']
        frame = r.get('frame')
        if not isinstance(frame, list) or not frame:
            errors.append(f'{cid} 的识别配置至少需要一个逐帧条件')
            continue
        for cond in frame:
            if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in CONDITIONS:
                errors.append(f'{cid} 含未知的逐帧条件 {cond}')
                continue
            kind, p = next(iter(cond.items()))
            try:
                objects = condition_objects(cond)
            except (KeyError, TypeError):
                errors.append(f'{cid} 的 {kind} 条件缺少必要参数')
                continue
            if kind == 'held' and ('anyOf' in p) == ('allOf' in p):
                errors.append(f'{cid} 的 held 条件须且只能有 anyOf 或 allOf 之一')
            lists = ([p.get('anyOf', p.get('allOf'))] if kind == 'held'
                     else [p['objects']] if kind in ('notHeld', 'pickedUp', 'putDown', 'seen', 'notSeen')
                     else [p['near']] if kind == 'handMotion'
                     else [p['from'], p['to']] if kind == 'contact' else [])
            if any(not values for values in lists):
                errors.append(f'{cid} 的 {kind} 条件需要至少选一个对象')
            for o in objects:
                if o not in declared:
                    errors.append(f'{cid} 引用的对象 {o} 未在工艺 objects 中声明')
                elif o not in bound:
                    errors.append(f'{cid} 引用的对象 {o} 未在工位绑定中映射到检测类别')
            spec = primitives['frame'][kind]['params']
            for key in ('point', 'absentTarget'):
                if key in p and p[key] not in spec.get(key, {}).get('values', []):
                    errors.append(f'{cid} 的 {kind}.{key} 取值无效')
            point = p.get('point', 'box')
            if point in ('tip', 'hiddenTip'):
                carrier = p['from'][0] if kind == 'contact' else p['subject']
                if not bound.get(carrier, {}).get('keypoints'):
                    errors.append(f'{cid} 使用笔头点，但对象 {carrier} 没有绑定关键点模型')
            for key, low, high, kinds in (('withinFrames', 1, 100, ('pickedUp', 'putDown', 'handMotion')),
                                          ('minCurl', 0, 1, ('held',)), ('minSpeed', 0, 1, ('handMotion',)),
                                          ('minBackAndForth', 1, 20, ('handMotion',)), ('reach', 0, 3, ('handMotion',))):
                if kind in kinds and key in p:
                    value = p[key]
                    integral = key == 'withinFrames'
                    if (type(value) is bool or not isinstance(value, int if integral else (int, float))
                            or not low <= value <= high or (key in ('minSpeed', 'reach') and value == 0)):
                        errors.append(f'{cid} 的 {kind}.{key} 须在 {low}～{high}' + ('（整数）' if integral else ''))
            if kind == 'inRegion':
                region = p['region']
                if region.get('part', 'box') not in ('box', 'upperHalf') or not (0 <= region.get('rimMargin', 0) <= 0.5):
                    errors.append(f'{cid} 的区域设置无效（part 为 box／upperHalf，rimMargin 在 0～0.5）')
        debounce = r.get('debounceFrames', defaults.get('debounceFrames'))
        if type(debounce) is not int or debounce < 1:
            errors.append(f'{cid} 的去抖帧数必须为正整数')
        unknown = r.get('maxUnknownFrames')
        if unknown is not None and (type(unknown) is not int or unknown < 0):
            errors.append(f'{cid} 的 maxUnknownFrames 必须为非负整数或 null')
        timed = timing(r, defaults)
        if timed['exitDebounceFrames'] is not None and (type(timed['exitDebounceFrames']) is not int
                                                        or timed['exitDebounceFrames'] < 1):
            errors.append(f'{cid} 的离开帧数必须为正整数或不填')
        if timed['voteFrames'] is not None and (type(timed['voteFrames']) is not int or timed['voteFrames'] < 3
                                                or timed['voteFrames'] % 2 == 0):
            errors.append(f'{cid} 的投票帧数必须为不小于 3 的奇数或不填')
        if timed['holdOccludedFrames'] is not None and (type(timed['holdOccludedFrames']) is not int
                                                        or timed['holdOccludedFrames'] < 0):
            errors.append(f'{cid} 的被挡保持帧数必须为非负整数或不填')
        for key in ('claimsCompletion', 'countUnits'):
            if key in r and type(r[key]) is not bool:
                errors.append(f'{cid} 的 {key} 必须为 true／false')
        if r.get('completionAt', 'end') not in COMPLETION_AT:
            errors.append(f'{cid} 的 completionAt 须为 end 或 start')
        for key, label in (('mergeGapS', '合并间隔'), ('minRunS', '最短持续')):
            if key in r and (type(r[key]) is bool or not isinstance(r[key], (int, float)) or not 0 <= r[key] <= 60):
                errors.append(f'{cid} 的{label}须在 0～60 秒')
        for key in ('target', 'evidenceLevel'):
            if key in r and r[key] not in params[key]['values']:
                errors.append(f'{cid} 的 {key} 取值无效')
        contacts = [cond['contact'] for cond in frame if 'contact' in cond]
        role_targets = binding.get('roles', {}).get(c['targets'], [])
        if r.get('target', 'role') == 'contact':
            if not contacts or not any(o in binding.get('identity', {}) for o in contacts[0]['to']):
                errors.append(f'{cid} 按接触解析目标，但被接触的对象没有身份规则')
        elif len(role_targets) > 1 and c['requirement']['type'] == 'coverage':
            warnings.append(f'{cid}：只能识别出是“{c["targets"]}”中的某一个，无法补齐具体位置，结果将为待复核')
        if r.get('evidenceLevel') == 'accepted':
            record = r.get('acceptance') or {}
            if record.get('fingerprint') != recognition_fingerprint(c, binding, recipe):
                errors.append(f'{cid} 标为已验收，但验收记录与当前识别配置或模型指纹不一致')
        if r.get('exclusiveGroup'):
            members.setdefault(r['exclusiveGroup'], []).append(c)
        key = (c['atom'], c['subject'], c['targets'])
        if key in seen:
            errors.append(f'{seen[key]} 与 {cid} 的动作、对象和目标角色相同，判定内核无法区分归属')
        seen[key] = cid
    for name, group in members.items():
        policy = groups.get(name, {}).get('onConflict')
        if policy not in primitives['groups']['onConflict']['values']:
            errors.append(f'互斥组 {name} 未在 recognitionGroups 中声明冲突处理')
        if len(group) < 2:
            warnings.append(f'互斥组 {name} 只有一个成员')
        frames = [json.dumps(c['recognition']['frame'], sort_keys=True) for c in group]
        if len(set(frames)) != len(frames):
            errors.append(f'互斥组 {name} 中有逐帧条件完全相同的检查项，无法区分')
    if 'standardSequence' in recipe:
        spec = recipe['standardSequence']
        sequence = spec.get('checks') if isinstance(spec, dict) else None
        ids = {c['id'] for c in checks}
        if not isinstance(sequence, list) or not sequence:
            errors.append('标准顺序至少需要一个检查项（不用时删除标准顺序）')
        else:
            unknown = [cid for cid in dict.fromkeys(sequence) if cid not in ids]
            if unknown:
                errors.append(f'标准顺序中的 {"、".join(map(str, unknown))} 不是带识别配置的检查项')
            missing = [c['id'] for c in checks if c['id'] not in sequence]
            if missing:
                warnings.append(f'标准顺序没有包含 {"、".join(missing)}：这些检查项的识别结果不经对齐，全部保留')
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def load_facts(facts_dir, binding):
    """{model id: {time key: record}} for every bound model, read from its facts file."""
    facts = {}
    for model, spec in binding['models'].items():
        path = Path(facts_dir) / spec['factsFile']
        if not path.exists():
            raise ValueError(f'画面信息目录缺少模型 {model} 的输出 {spec["factsFile"]}')
        facts[model] = {round(r['source_time_s'], 3): r for r in read_jsonl(path)}
    return facts


def build_frames(facts, binding, frame_size, start_s=None, end_s=None):
    models = binding['models']
    clock = binding['recognitionDefaults']['factsClock']
    pose_filter = binding['recognitionDefaults'].get('handPoseFilter', False)
    times = sorted(t for t in facts[clock] if (start_s is None or t >= start_s) and (end_s is None or t < end_s))
    frames = []
    for t in times:
        predictions, keypoints, hands = {}, {}, []
        for model, spec in models.items():
            record = facts[model].get(t)
            if spec['kind'] == 'detector':
                predictions[model] = record['predictions'] if record else []
            elif spec['kind'] == 'keypoints' and record is not None:
                keypoints[model] = record['pen']
            elif spec['kind'] == 'hands' and record is not None:
                hands = [hand_facts(h) for h in frame_hands(record, *frame_size)]
                if pose_filter:
                    hands = [h for h in hands if h['poseProblem'] is None]
        frames.append(Frame(t, predictions, [h['grip'] for h in hands], keypoints, binding['objects'], hands))
    return link(frames)


def frame_state(recognition, frame, ratio, min_keypoint_confidence, identity_rules):
    """(state, contact area, physical target or None) for one check in one frame.

    Conditions are an ordered AND: the first one that is not True decides.
    """
    area, target = 0.0, None
    for cond in recognition['frame']:
        kind, p = next(iter(cond.items()))
        if kind == 'held':
            state = held(p, frame, ratio)
        elif kind == 'notHeld':
            state = not_held(p, frame, ratio)
        elif kind == 'pickedUp':
            state = picked_up(p, frame, ratio)
        elif kind == 'putDown':
            state = put_down(p, frame, ratio)
        elif kind == 'handMotion':
            state = hand_motion(p, frame)
        elif kind == 'seen':
            state = seen(p, frame)
        elif kind == 'notSeen':
            state = not_seen(p, frame)
        elif kind == 'contact':
            state, hits, touched = contact(p, frame, min_keypoint_confidence)
            area = max(area, touched)
            ruled = [(obj, box) for obj, box in hits if obj in identity_rules]
            if state and len(ruled) == 1:
                obj, box = ruled[0]
                target = identities(frame, obj, identity_rules[obj]).get(tuple(box))
        else:
            state = in_region(p, frame, min_keypoint_confidence)
        if state is not True:
            return state, area, None
    return True, area, target


TIMING = ('exitDebounceFrames', 'voteFrames', 'holdOccludedFrames')


def timing(recognition, defaults):
    """Optional timing settings of a check, falling back to the station defaults; None when unset (off)."""
    return {key: recognition.get(key, defaults.get(key)) for key in TIMING}


def recognize(frames, recipe, binding, development_trust=(), source=None):
    """Observations (platform wire format) and per-frame states for every recognized check.

    With a standard sequence in the recipe, completions of the checks in it
    are aligned to that order (sequence_alignment); those left out are not
    sent to the kernel but returned as hints in the per-frame result, so a
    person can still see them.
    """
    defaults = binding['recognitionDefaults']
    ratio = defaults['maxGripDistanceRatio']
    min_conf = next((m.get('minBoxConfidence', 0) for m in binding['models'].values() if m['kind'] == 'keypoints'), 0)
    identity_rules = binding.get('identity', {})
    checks = recognized_checks(recipe)
    link(frames)
    times = [f.time_s for f in frames]
    states, areas, targets = {}, {}, {}
    for c in checks:
        results = [frame_state(c['recognition'], f, ratio, min_conf, identity_rules) for f in frames]
        states[c['id']] = [r[0] for r in results]
        areas[c['id']] = [r[1] for r in results]
        targets[c['id']] = [r[2] for r in results]
    groups = {}
    for c in checks:
        if c['recognition'].get('exclusiveGroup'):
            groups.setdefault(c['recognition']['exclusiveGroup'], []).append(c['id'])
    for name, ids in groups.items():
        policy = recipe['recognitionGroups'][name]['onConflict']
        for i in range(len(frames)):
            active = [k for k in ids if states[k][i]]
            if len(active) < 2:
                continue
            if policy == 'unknown':
                for k in active:
                    states[k][i] = None
            else:
                # Ties keep recipe order, like max() over the members.
                winner = max(active, key=lambda k: areas[k][i])
                for k in active:
                    if k != winner:
                        states[k][i] = False
    step = min((b - a for a, b in zip(times, times[1:]) if b > a), default=0.1)
    end_of = lambda j: times[j] if j < len(times) else times[-1] + step
    source = source or binding['sources'][0]['id']
    observations = []
    for c in checks:
        r = c['recognition']
        debounce = r.get('debounceFrames', defaults['debounceFrames'])
        timed = timing(r, defaults)
        effective = states[c['id']]
        if timed['holdOccludedFrames']:
            objects = sorted({o for cond in r['frame'] for o in condition_objects(cond)})
            hidden = occluded(frames, objects, max_age=timed['holdOccludedFrames'])
            effective = hold_occluded(effective, hidden, timed['holdOccludedFrames'])
        if timed['voteFrames']:
            effective = vote(effective, timed['voteFrames'])
        options = binding['roles'][c['targets']]
        accepted = r.get('evidenceLevel') == 'accepted'
        trusted = accepted or c['id'] in development_trust
        status = 'accepted' if accepted else ('development' if c['id'] in development_trust else 'candidate')
        at_start = r.get('completionAt', 'end') == 'start'
        spans = runs(times, effective, debounce, r.get('maxUnknownFrames'), timed['exitDebounceFrames'],
                     require_exit=not at_start)
        spans = refine_runs(times, spans, step, r.get('mergeGapS'), r.get('minRunS'))
        count = 0
        for n, (a, b, complete) in enumerate(spans):
            target = None
            if r.get('target', 'role') == 'contact':
                known = {targets[c['id']][i] for i in range(a, min(b, len(frames))) if states[c['id']][i]} - {None}
                target = next(iter(known)) if len(known) == 1 else None
            if target is None and len(options) == 1:
                target = options[0]
            if complete and r.get('countUnits'):
                count += 1
            # A persisting result (completionAt start) completes when it is first reached.
            observations.append({
                'id': f"{c['id']}-{n + 1}", 'check': c['id'], 'source': source,
                'start_s': times[a], 'end_s': end_of(a + 1) if at_start else end_of(b),
                'evidence_s': round(end_of(b) - times[a], 3), 'action': c['atom'], 'subject': c['subject'],
                'target': target, 'targetOptions': [] if target else list(options), 'trusted': trusted,
                'idle': False, 'status': status, 'confidence': None,
                'completed': True if complete and r.get('claimsCompletion', True) else None,
                'units': count if complete and r.get('countUnits') else None,
                'provider': f"识别配置 {c['id']}"})
    observations, hints = align_observations(observations, recipe)
    observations.sort(key=lambda o: (o['start_s'], o['end_s']))
    return observations, {'times': times, 'states': states, 'hints': hints}


def align_observations(observations, recipe):
    """(kept, hints): completions of sequenced checks that do not fit the standard sequence become hints.

    Checks outside the sequence pass through. Counted checks are renumbered
    over the kept completions, since counts are cumulative.
    """
    sequence = standard_sequence(recipe)
    if not sequence:
        return observations, []
    sequenced = [o for o in observations if o['check'] in sequence]
    chosen = {id(sequenced[i]) for i in align([(o['check'], o['end_s'], o['evidence_s']) for o in sequenced], sequence)}
    kept = [o for o in observations if o['check'] not in sequence or id(o) in chosen]
    hints = [dict(o, completed=None, units=None, hint='outOfSequence')
             for o in observations if o['check'] in sequence and id(o) not in chosen]
    counts = {}
    for o in sorted(kept, key=lambda o: (o['end_s'], o['start_s'])):
        if o['units'] is not None:
            counts[o['check']] = counts.get(o['check'], 0) + 1
            o['units'] = counts[o['check']]
    return kept, hints


def video_frame_size(video):
    import cv2
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f'无法打开视频: {video}')
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()


def model_vocabularies(binding):
    """Class names read from each bound detector's weights (needs ultralytics)."""
    from ultralytics import YOLO
    return {m: list(YOLO(str(ROOT / spec['weights'])).names.values())
            for m, spec in binding['models'].items() if spec['kind'] == 'detector'}


def main():
    parser = argparse.ArgumentParser(description='按工艺识别配置与工位绑定，从画面信息生成判定内核的观察')
    parser.add_argument('--facts', type=Path, required=True, help='extract_video_facts.py 输出目录')
    parser.add_argument('--recipe', type=Path, default=ROOT / 'app/recipes/oil-tank/v4.json')
    parser.add_argument('--binding', type=Path, default=ROOT / 'app/bindings/oil-tank-station40-reference/v3.json')
    parser.add_argument('--video', type=Path, default=ROOT / 'examples/input/40工位油箱组件.mp4', help='用于读取画面尺寸')
    parser.add_argument('--start', type=float)
    parser.add_argument('--end', type=float)
    parser.add_argument('--check-models', action='store_true', help='读取模型权重核对类别名')
    parser.add_argument('--output', type=Path, required=True, help='输出 observations.jsonl')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出已存在')
    try:
        recipe = json.loads(args.recipe.read_text(encoding='utf-8'))
        binding = json.loads(args.binding.read_text(encoding='utf-8'))
        vocab = model_vocabularies(binding) if args.check_models else None
        errors, warnings = recognition_errors(recipe, binding, model_classes=vocab)
        for w in warnings:
            print(f'提示：{w}')
        if errors:
            raise ValueError('；'.join(errors))
        frames = build_frames(load_facts(args.facts, binding), binding, video_frame_size(args.video),
                              args.start, args.end)
        observations, _ = recognize(frames, recipe, binding)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(''.join(json.dumps(o, ensure_ascii=False) + '\n' for o in observations), encoding='utf-8',
                           newline='\n')
    print(f'观察 {len(observations)} 条：{args.output.resolve()}')


if __name__ == '__main__':
    main()
