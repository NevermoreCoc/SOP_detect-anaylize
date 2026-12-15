"""Reviewed step timelines ("truth") of a recording, drafted from a run and corrected by a person.

A truth timeline marks only the recipe steps a person cares about: each
segment runs from the moment the step was started to the moment it was
completed, segments never overlap, and the time between them (transition
work, idle, anything outside the recipe) is left unmarked. Unmarked time
inside the reviewed window means "no step was completed here", so a
recognized completion there counts as a false alarm (user decision
2026-11-18; before, schema v2 was one contiguous track after
EricPomerantz/SOP). The same check done again is a new segment, never
merged. ``occluded`` marks a completion the person knows happened but the
camera cannot show; scoring keeps those apart.

Truth is ground truth for evaluating recognition, never evidence for a
run's judgment. Files are versioned and never rewritten (git tracks them
like published configs):
  <root>/<video sha256[:16]>/<recipe id>/v<n>.json   schema sop.truth.v3
A save names the version it was based on, so two people cannot silently
overwrite each other. No computer-vision dependencies.
"""
import datetime
import json
from pathlib import Path

from app.project_config import ROOT

SCHEMA = 'sop.truth.v3'
TRUTH_ROOT = ROOT / 'data' / 'truth'
EPS = 1e-6
JOIN = 0.01            # overlaps and window edges are tolerated within this (seconds)
MIN_LEN = 0.05
DRAFT_GAP_S = 0.3      # recognized pieces of one action closer than this are one completion
DRAFT_MIN_S = 1.0      # a draft completion this soon after the previous one is left out
GRACE_S = 1.0          # a recognized completion this long after the true one still matches it
# Observation decisions that say nothing about what happened in this recording.
NOT_OCCURRENCES = {'rejected', 'outside', 'unmatched', 'observed'}


def check_targets(recipe, binding):
    """{check id: {'title': ..., 'targets': [target ids]}} from a recipe and its station binding."""
    roles = binding.get('roles', {})
    out = {}
    for card in recipe['cards']:
        number = card['title'].split(' · ')[0]
        for c in card['checks']:
            out[c['id']] = {'title': f"{number} {c.get('title', c['id'])}", 'targets': list(roles.get(c.get('targets'), []))}
    return out


def _r(t):
    return round(float(t), 2)


def normalize(rows):
    """Rounded rows sorted by time, unknown keys dropped."""
    return [{'check': row['check'], 'target': row.get('target') or None,
             'start_s': _r(row['start_s']), 'end_s': _r(row['end_s']),
             'occluded': bool(row.get('occluded')), 'note': str(row.get('note') or '').strip()}
            for row in sorted(rows, key=lambda r: (float(r['start_s']), float(r['end_s'])))]


def row_errors(rows, checks, window):
    """Problems that make rows unusable as a truth timeline of the window, as messages with 1-based row numbers."""
    if not rows:
        return ['还没有标任何工步']
    errors, previous = [], None
    title = lambda c: checks[c]['title'] if c in checks else c  # noqa: E731
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f'第{n}行不是对象')
            continue
        check = row.get('check')
        if check not in checks:
            errors.append(f'第{n}行：工艺里没有检查项 {check!r}')
        try:
            start, end = float(row['start_s']), float(row['end_s'])
        except (KeyError, TypeError, ValueError):
            errors.append(f'第{n}行：开始和结束须是秒数')
            continue
        if end - start < MIN_LEN - 1e-6:
            errors.append(f'第{n}行（{title(check)}）：完成须晚于开始')
        if start < window['start_s'] - JOIN or end > window['end_s'] + JOIN:
            errors.append(f'第{n}行（{title(check)}）须在 {window["start_s"]:g}～{window["end_s"]:g} 秒之内')
        if previous is not None and start < previous - JOIN:
            errors.append(f'第{n}行（{title(check)}）从 {start:g} 秒开始，与上一行（到 {previous:g} 秒）重叠')
        target = row.get('target') or None
        if target is not None and check in checks and target not in checks[check]['targets']:
            errors.append(f'第{n}行（{title(check)}）：目标 {target!r} 不属于该检查项')
        previous = end if previous is None else max(previous, end)
    return errors


def completions(observations, window):
    """Recognized completions: attributed observations merged per check and target, ending inside the window."""
    pieces = []
    for o in observations:
        if not o.get('check') or o.get('decision') in NOT_OCCURRENCES:
            continue
        options = o.get('targetOptions') or []
        target = o.get('target') or (options[0] if len(options) == 1 else None)
        pieces.append({'check': o['check'], 'target': target, 'options': list(options), 'start_s': o['start_s'],
                       'end_s': o['end_s'], 'ids': [o.get('id')], 'status': o.get('status')})
    pieces.sort(key=lambda p: (p['check'], p['target'] or '', p['start_s']))
    merged = []
    for p in pieces:
        last = merged[-1] if merged else None
        if last and (last['check'], last['target']) == (p['check'], p['target']) \
                and p['start_s'] <= last['end_s'] + DRAFT_GAP_S:
            last['end_s'] = max(last['end_s'], p['end_s'])
            last['ids'] += p['ids']
        else:
            merged.append(p)
    inside = [m for m in merged if window['start_s'] + EPS < m['end_s'] <= window['end_s'] + EPS]
    return sorted(inside, key=lambda m: (m['end_s'], m['start_s']))


DRAFT_MODES = ('recognized', 'sequence', 'blank')


def draft_from_observations(observations, window, mode='recognized'):
    """Segments to start from: each recognized completion over its recognized span, the rest unmarked.

    Drafts are cleaned so a person reviews steps, not recognition noise: the
    same step reported back to back is one segment done at its last report,
    and a completion less than DRAFT_MIN_S after the previous one is left out
    (the earlier one is kept). A span that would overlap the previous segment
    starts where that one ends. Modes:
      recognized  every cleaned completion;
      sequence    one segment per step and target, at its last completion;
      blank       nothing, to be marked while watching.
    """
    if mode not in DRAFT_MODES:
        raise ValueError(f'未知的起草方式 {mode!r}')
    found = [] if mode == 'blank' else completions(observations, window)
    if mode == 'sequence':
        last = {(c['check'], c['target']): c for c in found}
        found = sorted(last.values(), key=lambda c: (c['end_s'], c['start_s']))
    rows = []
    for c in found:
        end, previous = min(c['end_s'], window['end_s']), rows[-1] if rows else None
        if previous and (previous['check'], previous['target']) == (c['check'], c['target']):
            previous['end_s'] = end
            continue
        start = max(c['start_s'], window['start_s'], previous['end_s'] if previous else window['start_s'])
        if (previous is None or end - previous['end_s'] >= DRAFT_MIN_S) and end - start >= MIN_LEN:
            rows.append({'check': c['check'], 'target': c['target'], 'start_s': start, 'end_s': end})
    return normalize(rows)


def drafts(observations, window):
    """Every draft mode of a run, for the editor to choose from."""
    return {mode: draft_from_observations(observations, window, mode) for mode in DRAFT_MODES}


def _compatible(row, c):
    if row['target'] is None or (c['target'] is None and not c['options']):
        return True
    return row['target'] == c['target'] or (c['target'] is None and row['target'] in c['options'])


def _median(values):
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def compare(rows, observations, window, grace=GRACE_S, recognizable=None):
    """Recognized completions against the truth timeline inside a window.

    A recognized completion matches a true step segment of the same check
    (and a compatible target) when it ends inside that segment, or at most
    ``grace`` seconds after the true completion. Unmatched recognized
    completions are extras (false alarms), including those in unmarked time;
    ``during`` names the segment they fell in, or None for unmarked time. The error is recognized
    minus true completion time. Every attributed observation counts,
    candidates included: this scores recognition, not the kernel's verdict.
    True completions marked occluded that nothing matched are reported
    apart from misses.

    Operational rates (after Ultralytics' per-requirement release metrics):
    needsReview counts matches whose evidence is not accepted, so a person
    still has to confirm; with ``recognizable`` (ids of checks that have a
    recognition config), unavailable counts true completions of checks that
    recognition cannot see at all.
    """
    steps = [r for r in rows if window['start_s'] + EPS < r['end_s'] <= window['end_s'] + EPS]
    detected = completions(observations, window)
    pairs = sorted((abs(c['end_s'] - r['end_s']), i, j) for i, r in enumerate(steps) for j, c in enumerate(detected)
                   if r['check'] == c['check'] and _compatible(r, c)
                   and r['start_s'] - EPS <= c['end_s'] <= r['end_s'] + grace + EPS)
    used_t, used_c, matches = set(), set(), []
    for _, i, j in pairs:
        if i in used_t or j in used_c:
            continue
        used_t.add(i), used_c.add(j)
        matches.append((steps[i], detected[j], round(detected[j]['end_s'] - steps[i]['end_s'], 3)))

    def during(t):
        row = next((r for r in rows if r['start_s'] - EPS <= t <= r['end_s'] + EPS), None)
        return row['check'] if row else None

    per_check = {}
    for check in sorted({r['check'] for r in steps} | {c['check'] for c in detected}):
        mine = [(r, c, e) for r, c, e in matches if r['check'] == check]
        missed = [r for i, r in enumerate(steps) if r['check'] == check and i not in used_t]
        errors = [abs(e) for _, _, e in mine]
        per_check[check] = {
            'truth': sum(r['check'] == check for r in steps),
            'detected': sum(c['check'] == check for c in detected),
            'matched': len(mine),
            'missed': [r for r in missed if not r['occluded']],
            'missedOccluded': [r for r in missed if r['occluded']],
            'extra': [{'ids': c['ids'], 'start_s': c['start_s'], 'end_s': c['end_s'], 'target': c['target'],
                       'status': c['status'], 'during': during(c['end_s'])}
                      for j, c in enumerate(detected) if c['check'] == check and j not in used_c],
            'errors_s': [e for _, _, e in mine],
            'medianError_s': _median(errors),
            'maxError_s': max(errors, default=None),
            'needsReview': sum(1 for _, c, _ in mine if c['status'] != 'accepted'),
            'unavailable': sum(r['check'] == check for r in steps)
                if recognizable is not None and check not in recognizable else 0,
        }
    visible = [r for r in steps if not r['occluded']]
    matched_visible = sum(1 for r, _, _ in matches if not r['occluded'])
    errors = [abs(e) for _, _, e in matches]
    signed = [e for _, _, e in matches]
    return {'window': window, 'graceS': grace, 'perCheck': per_check,
            'totals': {'truth': len(steps), 'truthVisible': len(visible), 'detected': len(detected),
                       'matched': len(matches), 'matchedVisible': matched_visible,
                       'recall': matched_visible / len(visible) if visible else None,
                       'precision': len(matches) / len(detected) if detected else None,
                       'f1': 2 * len(matches) / (len(steps) + len(detected)) if steps or detected else None,
                       'meanDelay_s': round(sum(signed) / len(signed), 3) if signed else None,
                       'orderSimilarity': order_similarity([r['check'] for r in sorted(steps, key=lambda r: r['end_s'])],
                                                           [c['check'] for c in sorted(detected, key=lambda c: c['end_s'])]),
                       'medianError_s': _median(errors), 'maxError_s': max(errors, default=None),
                       'falseAlarms': len(detected) - len(matches),
                       'reviewRate': sum(c['needsReview'] for c in per_check.values()) / len(matches) if matches else None,
                       'unavailableRate': (sum(c['unavailable'] for c in per_check.values()) / len(steps)
                                           if steps and recognizable is not None else None)}}


def order_similarity(true_order, recognized_order):
    """How alike two step orders are: 1 - edit distance / longer length, after merging back-to-back repeats.

    Back-to-back reports of one step are one completion in order terms, so
    fragments do not count as order errors; extras, misses and swaps do.
    None when both are empty.
    """
    merge = lambda seq: [x for i, x in enumerate(seq) if i == 0 or seq[i - 1] != x]  # noqa: E731
    a, b = merge(list(true_order)), merge(list(recognized_order))
    if not a and not b:
        return None
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return round(1 - previous[-1] / max(len(a), len(b)), 3)


def _outside(rows, window):
    """The parts of rows outside a window (a row across its edge is cut there)."""
    kept = []
    for r in rows:
        if r['start_s'] < window['start_s'] - EPS:
            kept.append({**r, 'end_s': min(r['end_s'], window['start_s'])})
        if r['end_s'] > window['end_s'] + EPS:
            kept.append({**r, 'start_s': max(r['start_s'], window['end_s'])})
    return [r for r in kept if r['end_s'] - r['start_s'] >= MIN_LEN]


def _union(windows):
    merged = []
    for w in sorted(windows, key=lambda w: w['start_s']):
        if merged and w['start_s'] <= merged[-1]['end_s'] + EPS:
            merged[-1]['end_s'] = max(merged[-1]['end_s'], w['end_s'])
        else:
            merged.append(dict(w))
    return merged


class TruthStore:
    def __init__(self, root=TRUTH_ROOT):
        self.root = Path(root)

    def folder(self, video_sha, recipe_id):
        if not video_sha or any(c not in '0123456789abcdef' for c in video_sha):
            raise ValueError('无效的录像指纹')
        if not recipe_id or any(c in recipe_id for c in '/\\.'):
            raise ValueError('无效的工艺编号')
        return self.root / video_sha[:16] / recipe_id

    def versions(self, video_sha, recipe_id):
        folder = self.folder(video_sha, recipe_id)
        return sorted(int(p.stem[1:]) for p in folder.glob('v*.json') if p.stem[1:].isdigit())

    def read(self, video_sha, recipe_id, version=None):
        versions = self.versions(video_sha, recipe_id)
        if not versions:
            return None
        version = versions[-1] if version is None else version
        if version not in versions:
            raise KeyError(f'真值 v{version}')
        return json.loads((self.folder(video_sha, recipe_id) / f'v{version}.json').read_text(encoding='utf-8'))

    def save(self, video_sha, recipe_id, recipe_version, window, rows, checks, by, based_on, note='', run_id=None):
        """Write the next version: this window's timeline replaces what was there, the rest is kept."""
        by = str(by or '').strip()
        if not by:
            raise ValueError('请填写保存人姓名')
        rows = normalize(rows) if all(isinstance(r, dict) and 'check' in r and 'start_s' in r and 'end_s' in r
                                      for r in rows) else rows
        errors = row_errors(rows, checks, window)
        if errors:
            raise ValueError('；'.join(errors))
        versions = self.versions(video_sha, recipe_id)
        latest = versions[-1] if versions else None
        if based_on != latest:
            raise ValueError(f'真值已有更新的版本 v{latest}，请重新载入后再改' if latest
                             else '还没有已保存的真值，不能基于旧版本保存')
        previous = self.read(video_sha, recipe_id) if latest else None
        reviewed = _union((previous['reviewed'] if previous else []) + [dict(window)])
        kept = _outside(previous['rows'], window) if previous else []
        version = (latest or 0) + 1
        doc = {'schemaVersion': SCHEMA, 'videoSha256': video_sha, 'recipeId': recipe_id, 'recipeVersion': recipe_version,
               'version': version, 'basedOn': latest, 'reviewed': reviewed,
               'rows': sorted(kept + rows, key=lambda r: (r['start_s'], r['end_s'])),
               'by': by, 'at': datetime.datetime.now().isoformat(timespec='seconds'), 'note': str(note or '').strip(),
               'fromRun': run_id}
        folder = self.folder(video_sha, recipe_id)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f'v{version}.json').open('x', encoding='utf-8', newline='\n') as handle:  # never overwrite
            handle.write(json.dumps(doc, ensure_ascii=False, indent=2) + '\n')
        return doc
