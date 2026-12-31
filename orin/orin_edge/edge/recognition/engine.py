"""工艺驱动的识别：画面事实 + 工艺 + 工位绑定 → 内核观察（observations）。

职责：逐检查项把绑定里的逐帧条件（对逻辑对象、时序、目标规则、证据等级的声明）跑成三值状态，
去抖成段后输出观察；另外把观察按工艺的标准顺序对齐。
输入输出：输入是 facts（{模型名: {采样时刻: 记录}}）、已发布工艺与工位绑定；输出是
(observations, {'times','states','hints'})——观察用平台线格式，逐帧状态供页面回放。
边界：只产出观察，判定全部留在 edge.judging.kernel；观察里带检查项自己的动作、对象与目标角色，
不出现标签整数，也不读视频、不加载模型。
"""
import hashlib
import json
from pathlib import Path

from edge.facts.hands import frame_hands, hand_facts
from edge.tools.paths import ROOT
from edge.recognition.primitives import (Frame, contact, hand_motion, held, hold_occluded, identities, in_region, link,
                                    not_held, not_seen, occluded, picked_up, put_down, refine_runs, runs, seen, vote)
from edge.recognition.alignment import align

PRIMITIVES_PATH = ROOT / 'config/pushed/vocabulary.json'
CONDITIONS = ('held', 'notHeld', 'contact', 'inRegion', 'pickedUp', 'putDown', 'handMotion', 'seen', 'notSeen')
COMPLETION_AT = ('end', 'start')


def load_primitives():
    """读取 config/pushed/vocabulary.json 的 recognition 段：识别原语的取值说明与时序参数（校验用的词表来源）。"""
    return json.loads(PRIMITIVES_PATH.read_text(encoding='utf-8'))['recognition']


def recognized_checks(recipe):
    """工艺里带 recognition 段（即真正参与识别）的检查项列表。"""
    return [c for card in recipe['cards'] for c in card['checks'] if c.get('recognition')]


def condition_objects(condition):
    """一个逐帧条件涉及的所有逻辑对象名。

    condition: 单键 dict，如 {'held': {...}}、{'contact': {...}}；按条件种类取对应的对象字段
    （held 的 anyOf／allOf、contact 的 from 与 to 等）。
    返回：对象名列表，可能重复；未知种类按区域条件处理，取 subject 与 region.of。
    异常：缺少必要参数时抛 KeyError／TypeError（校验阶段会转成可读错误）。
    """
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
    """工艺的标准完成顺序（检查项 id 列表）；工艺没给标准顺序时返回 []。"""
    return list((recipe.get('standardSequence') or {}).get('checks') or [])


def recognition_fingerprint(check, binding, recipe=None):
    """验收记录所担保对象的指纹：该检查项的识别配置加上它用到的模型。

    check: 工艺检查项；binding: 工位绑定；recipe: 整个工艺（可选，用于把标准顺序也算进指纹）。
    计算方式：把 recognition 里除 evidenceLevel／acceptance／note 之外的内容、用到对象的绑定登记、
    这些模型的 sha256 与工位默认值一起规范化（sort_keys）后取 sha256。
    关键约束：若该检查项属于标准顺序，标准顺序也要进指纹——对齐会决定它的哪几次完成被保留。
    返回：十六进制摘要字符串；换模型或改识别配置都会变，从而让 accepted 自动退回。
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
    """检查工艺与工位绑定的识别部分，返回 (errors, warnings)。

    recipe: 已发布工艺；binding: 工位绑定；primitives: 可选的原语说明表（不给则读 config/pushed/vocabulary.json 的 recognition 段）；
    model_classes: 可选的 {模型 id: 类别名列表}（从权重里读出来），用来核对绑定的类别是否在模型词表里。
    检查范围：默认值（抓握距离比例、作为时钟的检测模型）、对象到模型／类别的映射、身份规则、
    逐帧条件的种类与参数、去抖与可选的时序参数、计数与完成声明、目标解析方式、
    accepted 的验收指纹、互斥组声明、动作／对象／目标角色是否重复（内核无法区分归属）、
    以及标准顺序是否覆盖到位。
    errors 表示不能上线；warnings 表示可以跑但结果可能不如预期。
    返回：两个去重后的字符串列表。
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


def build_frames(facts, binding, frame_size, start_s=None, end_s=None):
    """把 facts 记录整理成逐帧的 Frame 列表（并按时间链接，供回看条件用）。

    facts: {模型名: {采样时刻: 记录}}；binding: 工位绑定（用它的 factsClock 决定有哪些帧）；
    frame_size: (宽, 高)，把归一化关键点还原成像素；start_s / end_s: 可选取帧时间范围（左闭右开）。
    hands 由手部记录换算；若绑定打开了 handPoseFilter，会先丢掉「看着不像手」的候选。
    返回：link() 之后的 Frame 列表。
    """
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
    """某个检查项在某一帧的 (状态, 接触面积, 物理目标或 None)。

    recognition: 检查项的 recognition 段；frame: 当前帧；ratio: 抓握距离容差比例；
    min_keypoint_confidence: 关键点（笔头）最低框置信度；identity_rules: 绑定的身份规则。
    算法：逐帧条件是按顺序求与（AND）——第一个不为 True 的条件直接决定本帧结果，
    因此条件顺序即优先级，也决定了能拿到哪些副作用（接触面积、由接触解析出的目标）。
    目标解析：只有当接触命中的对象恰好有一个带身份规则时，才按该规则定出物理目标；
    定不出就返回 None（交由上层补全或转复核）。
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
    """检查项可选的时序设置，缺项回落到工位默认值；未配置的项为 None（表示关闭）。

    recognition: 检查项的 recognition 段；defaults: 绑定的 recognitionDefaults。
    返回：{'exitDebounceFrames', 'voteFrames', 'holdOccludedFrames'} 三项的合并结果。
    """
    return {key: recognition.get(key, defaults.get(key)) for key in TIMING}


def recognize(frames, recipe, binding, development_trust=(), source=None):
    """对每个带识别配置的检查项给出观察（平台线格式）与逐帧状态。

    frames: 已链接的 Frame 列表；recipe: 已发布工艺；binding: 工位绑定；
    development_trust: 额外信任的检查项 id（无验收记录时也能产出可信证据）；
    source: 证据来源 id，不给则取绑定的第一个来源。
    流程：逐检查项逐帧求三值状态 → 互斥组按面积裁决（冲突时置未知或只留一个）→ 可选的
    被挡保持、投票与去抖成段 → 合并／过滤过短的段 → 每段生成一条观察（完成状态、数量、目标）。
    证据等级：accepted 只在有验收记录时成立，否则是 development／candidate（不可信只作候选）。
    标准顺序：若工艺给了标准顺序，属其中的检查项的完成会经 alignment 对齐，落选的不送给内核，
    而是作为 hints 返回，让人仍能看到它们。
    返回：(observations, {'times': 帧时刻列表, 'states': {检查项: 状态序列}, 'hints': 落选完成})。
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
                # 并列时按工艺里的先后取第一个，效果等同对成员取 max()。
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
            # 持续型结果（completionAt 为 start）在第一次达到时就算完成。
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
    """返回 (kept, hints)：属于标准顺序但对不上顺序的完成变成提示。

    不在标准顺序里的检查项原样通过——它们不经对齐，全部保留。
    计数类检查项在保留的完成里重新编号，因为数量是累计值，删掉中间几次后必须重算。
    observations: recognize 产出的观察列表；recipe: 提供标准顺序的工艺。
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

