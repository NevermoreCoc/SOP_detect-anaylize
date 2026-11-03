"""Reviewed step timelines ("truth") of a recording, drafted from a run and corrected by a person.

A truth row is one occurrence of a recipe check's action: the same meaning as a
recognition observation (start and end of the action, and the physical target
when the check has several). It is ground truth for evaluation, never evidence
for a run's judgment. ``occluded`` marks an occurrence the person knows happened
but the camera cannot show; it is kept apart when scoring recognition.

Files are versioned and never rewritten (git tracks them like published configs):
  <root>/<video sha256[:16]>/<recipe id>/v<n>.json   schema sop.truth.v1
A save names the version it was based on, so two people cannot silently
overwrite each other. No computer-vision dependencies.
"""
import datetime
import json
from pathlib import Path

from project_config import ROOT

SCHEMA = 'sop.truth.v1'
TRUTH_ROOT = ROOT / 'data' / 'truth'
EPS = 1e-6
MIN_IOU = 0.3
DRAFT_GAP_S = 0.3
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
    """Rounded, complete rows sorted by time; unknown keys dropped."""
    out = []
    for row in rows:
        out.append({'check': row['check'], 'target': row.get('target') or None,
                    'start_s': _r(row['start_s']), 'end_s': _r(row['end_s']),
                    'occluded': bool(row.get('occluded')), 'note': str(row.get('note') or '').strip()})
    return sorted(out, key=lambda r: (r['start_s'], r['end_s'], r['check'], r['target'] or ''))


def row_errors(rows, checks, window):
    """Problems that make rows unusable as truth, as messages with 1-based row numbers."""
    errors = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f'第{n}行不是对象')
            continue
        check = row.get('check')
        if check not in checks:
            errors.append(f'第{n}行：工艺里没有检查项 {check!r}')
            continue
        try:
            start, end = float(row['start_s']), float(row['end_s'])
        except (KeyError, TypeError, ValueError):
            errors.append(f'第{n}行：开始和结束须是秒数')
            continue
        if end - start < 0.05:
            errors.append(f'第{n}行（{checks[check]["title"]}）：结束须晚于开始')
        if start < window['start_s'] - EPS or end > window['end_s'] + EPS:
            errors.append(f'第{n}行（{checks[check]["title"]}）：超出时间段 {window["start_s"]:g}～{window["end_s"]:g} 秒')
        target = row.get('target') or None
        if target is not None and target not in checks[check]['targets']:
            errors.append(f'第{n}行（{checks[check]["title"]}）：目标 {target!r} 不属于该检查项')
    return errors


def draft_from_observations(observations, window):
    """Rows a person starts from: every occurrence the run attributed to a check, merged per check and target."""
    rows = []
    for o in observations:
        if not o.get('check') or o.get('decision') in NOT_OCCURRENCES:
            continue
        start, end = max(o['start_s'], window['start_s']), min(o['end_s'], window['end_s'])
        if end - start < EPS:
            continue
        options = o.get('targetOptions') or []
        target = o.get('target') or (options[0] if len(options) == 1 else None)
        rows.append({'check': o['check'], 'target': target, 'start_s': start, 'end_s': end})
    rows.sort(key=lambda r: (r['check'], r['target'] or '', r['start_s']))
    merged = []
    for row in rows:
        last = merged[-1] if merged else None
        if last and (last['check'], last['target']) == (row['check'], row['target']) \
                and row['start_s'] <= last['end_s'] + DRAFT_GAP_S:
            last['end_s'] = max(last['end_s'], row['end_s'])
        else:
            merged.append(dict(row))
    return normalize(merged)


def _iou(a, b):
    inter = min(a['end_s'], b['end_s']) - max(a['start_s'], b['start_s'])
    if inter <= 0:
        return 0.0
    return inter / (max(a['end_s'], b['end_s']) - min(a['start_s'], b['start_s']))


def _compatible(row, o):
    target = o.get('target')
    options = o.get('targetOptions') or []
    if row['target'] is None or (target is None and not options):
        return True
    return row['target'] == target or (target is None and row['target'] in options)


def _median(values):
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def compare(rows, observations, window, min_iou=MIN_IOU):
    """Recognition against truth inside a window, per check: matches, misses, extras and timing errors.

    Every attributed observation counts as a detection, candidates included:
    this scores recognition, not the kernel's verdict. Occluded truth rows that
    nothing detected are reported apart from misses.
    """
    inside = lambda x: x['end_s'] > window['start_s'] + EPS and x['start_s'] < window['end_s'] - EPS
    truth = [r for r in rows if inside(r)]
    detected = [o for o in observations if o.get('check') and o.get('decision') not in NOT_OCCURRENCES and inside(o)]
    pairs = sorted(((_iou(r, o), i, j) for i, r in enumerate(truth) for j, o in enumerate(detected)
                    if r['check'] == o['check'] and _compatible(r, o)), reverse=True)
    used_t, used_o, matches = set(), set(), []
    for iou, i, j in pairs:
        if iou < min_iou or i in used_t or j in used_o:
            continue
        used_t.add(i), used_o.add(j)
        matches.append((truth[i], detected[j], iou))
    checks = sorted({r['check'] for r in truth} | {o['check'] for o in detected})
    per_check = {}
    for check in checks:
        mine = [(t, o, iou) for t, o, iou in matches if t['check'] == check]
        missed = [r for i, r in enumerate(truth) if r['check'] == check and i not in used_t]
        per_check[check] = {
            'truth': sum(r['check'] == check for r in truth),
            'detected': sum(o['check'] == check for o in detected),
            'matched': len(mine),
            'missed': [r for r in missed if not r['occluded']],
            'missedOccluded': [r for r in missed if r['occluded']],
            'extra': [{k: o.get(k) for k in ('id', 'start_s', 'end_s', 'target', 'status')}
                      for j, o in enumerate(detected) if o['check'] == check and j not in used_o],
            'startError_s': _median([abs(o['start_s'] - t['start_s']) for t, o, _ in mine]),
            'endError_s': _median([abs(o['end_s'] - t['end_s']) for t, o, _ in mine]),
        }
    visible = [r for r in truth if not r['occluded']]
    matched_visible = sum(1 for t, _, _ in matches if not t['occluded'])
    return {'window': window, 'minIou': min_iou, 'perCheck': per_check,
            'totals': {'truth': len(truth), 'truthVisible': len(visible), 'detected': len(detected),
                       'matched': len(matches), 'matchedVisible': matched_visible,
                       'recall': matched_visible / len(visible) if visible else None,
                       'precision': len(matches) / len(detected) if detected else None}}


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
        found = []
        for path in folder.glob('v*.json'):
            if path.stem[1:].isdigit():
                found.append(int(path.stem[1:]))
        return sorted(found)

    def read(self, video_sha, recipe_id, version=None):
        versions = self.versions(video_sha, recipe_id)
        if not versions:
            return None
        version = versions[-1] if version is None else version
        if version not in versions:
            raise KeyError(f'真值 v{version}')
        return json.loads((self.folder(video_sha, recipe_id) / f'v{version}.json').read_text(encoding='utf-8'))

    def save(self, video_sha, recipe_id, recipe_version, window, rows, checks, by, based_on, note='', run_id=None):
        """Write the next version. Rows of the previous version outside this window are kept."""
        by = str(by or '').strip()
        if not by:
            raise ValueError('请填写保存人姓名')
        errors = row_errors(rows, checks, window)
        if errors:
            raise ValueError('；'.join(errors))
        versions = self.versions(video_sha, recipe_id)
        latest = versions[-1] if versions else None
        if based_on != latest:
            raise ValueError(f'真值已有更新的版本 v{latest}，请重新载入后再改' if latest
                             else '还没有已保存的真值，不能基于旧版本保存')
        previous = self.read(video_sha, recipe_id) if latest else None
        kept, span = [], dict(window)
        if previous:
            old = previous['window']
            kept = [r for r in previous['rows'] if r['end_s'] <= window['start_s'] + EPS or r['start_s'] >= window['end_s'] - EPS]
            span = {'start_s': min(old['start_s'], window['start_s']), 'end_s': max(old['end_s'], window['end_s'])}
        version = (latest or 0) + 1
        doc = {'schemaVersion': SCHEMA, 'videoSha256': video_sha, 'recipeId': recipe_id, 'recipeVersion': recipe_version,
               'version': version, 'basedOn': latest, 'window': span, 'rows': normalize(kept + list(rows)),
               'by': by, 'at': datetime.datetime.now().isoformat(timespec='seconds'), 'note': str(note or '').strip(),
               'fromRun': run_id}
        folder = self.folder(video_sha, recipe_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'v{version}.json'
        with path.open('x', encoding='utf-8', newline='\n') as handle:  # never overwrite a version
            handle.write(json.dumps(doc, ensure_ascii=False, indent=2) + '\n')
        return doc
