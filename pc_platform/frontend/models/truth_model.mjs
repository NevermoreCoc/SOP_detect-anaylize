// Editing a truth timeline on the replay page: pure state changes with undo, no DOM.
// A truth timeline marks only the recipe steps a person cares about: rows {check, target, start_s, end_s, occluded,
// note}, each from the moment the step was started to the moment it was completed, sorted and never overlapping.
// Time between rows is unmarked (transition work, idle, anything outside the recipe): scoring reads it as "no step
// completed here". Marking is two presses: one where the step starts (pending), one where it is completed.

const MIN_LEN = 0.05;
const r2 = t => Math.round(t * 100) / 100;
let uidSeq = 0;
const withUid = row => ({...row, uid: row.uid ?? `t${++uidSeq}`});
const strip = ({uid, ...row}) => row;
const blank = row => ({target: null, occluded: false, note: '', ...row});

// Rows inside the window, sorted, rounded; zero-length rows go, and a row overlapping the one before starts where
// that one ends (too short then, it goes).
export function normalize(rows, window) {
  const out = [];
  for (const row of [...rows].sort((a, b) => a.start_s - b.start_s || a.end_s - b.end_s)) {
    const start = r2(Math.max(row.start_s, window.start_s, out.at(-1)?.end_s ?? -Infinity));
    const end = r2(Math.min(row.end_s, window.end_s));
    if (end - start >= MIN_LEN - 1e-9) out.push({...row, start_s: start, end_s: end});
  }
  return out;
}

export function createEditor(rows = [], window = null) {
  const list = rows.map(r => withUid(blank(r)));
  return {rows: window ? normalize(list, window) : list, selected: null, pending: null, undo: [], redo: []};
}

function commit(state, rows, extra = {}) {
  const selected = extra.selected !== undefined ? extra.selected : state.selected;
  return {...state, ...extra, rows, selected: rows.some(r => r.uid === selected) ? selected : null,
    undo: [...state.undo, state.rows].slice(-200), redo: []};
}

// ── Marking: the first press starts a step at t, the second completes it ──
export function begin(state, label, t) {
  return {...state, pending: {check: label.check, target: label.target ?? null, start_s: r2(t)}, selected: null};
}
export const cancel = state => ({...state, pending: null});

// The pending step becomes a row up to t. Marked time wins: rows it covers go, rows it overlaps are cut back.
// Too short (or no pending step) changes nothing.
export function finish(state, t, window) {
  const p = state.pending;
  if (!p) return state;
  const a = r2(Math.max(Math.min(p.start_s, t), window.start_s)), b = r2(Math.min(Math.max(p.start_s, t), window.end_s));
  if (b - a < MIN_LEN) return state;
  const kept = [];
  for (const r of state.rows) {
    if (r.end_s <= a || r.start_s >= b) kept.push(r);
    else if (r.start_s < a) kept.push({...r, end_s: a});
    else if (r.end_s > b) kept.push({...r, start_s: b});
  }
  const added = withUid(blank({check: p.check, target: p.target, start_s: a, end_s: b}));
  const rows = normalize([...kept.filter(r => r.end_s - r.start_s >= MIN_LEN), added], window);
  return commit(state, rows, {pending: null, selected: null});
}

// ── Editing a row ──
// A row's start or end moves to t, staying inside the gap around it and at least MIN_LEN long.
function withEdge(rows, uid, edge, t, window) {
  const i = rows.findIndex(r => r.uid === uid);
  if (i < 0) return rows;
  const row = rows[i];
  const at = edge === 'start'
    ? Math.min(Math.max(t, rows[i - 1]?.end_s ?? window.start_s), row.end_s - MIN_LEN)
    : Math.max(Math.min(t, rows[i + 1]?.start_s ?? window.end_s), row.start_s + MIN_LEN);
  if (r2(at) === row[edge === 'start' ? 'start_s' : 'end_s']) return rows;
  return rows.map((r, j) => (j === i ? {...r, [edge === 'start' ? 'start_s' : 'end_s']: r2(at)} : r));
}
export function moveEdge(state, uid, edge, t, window) {
  const rows = withEdge(state.rows, uid, edge, t, window);
  return rows === state.rows ? state : commit(state, rows);
}
// Live drag: replace without history; `finishDrag` records the whole drag as one step.
export function dragEdge(state, uid, edge, t, window) {
  return {...state, rows: withEdge(state.rows, uid, edge, t, window)};
}
export function finishDrag(state, before) {
  return before === state.rows ? state : {...state, undo: [...state.undo, before].slice(-200), redo: []};
}

export function setLabel(state, uid, label) {
  return commit(state, state.rows.map(r => (r.uid === uid ? {...r, check: label.check, target: label.target ?? null} : r)));
}
export function setFields(state, uid, fields) {
  return commit(state, state.rows.map(r => (r.uid === uid ? {...r, ...fields} : r)));
}
// The row goes and its time becomes unmarked.
export function removeRow(state, uid) {
  return state.rows.some(r => r.uid === uid) ? commit(state, state.rows.filter(r => r.uid !== uid), {selected: null}) : state;
}
// The whole timeline replaced (another draft, or cleared), as one undoable step.
export function replaceAll(state, rows, window) {
  return commit(state, normalize(rows.map(r => withUid(blank(r))), window), {selected: null, pending: null});
}

export function undo(state) {
  if (!state.undo.length) return state;
  const rows = state.undo.at(-1);
  return {...state, rows, undo: state.undo.slice(0, -1), redo: [...state.redo, state.rows], pending: null,
    selected: rows.some(r => r.uid === state.selected) ? state.selected : null};
}
export function redo(state) {
  if (!state.redo.length) return state;
  const rows = state.redo.at(-1);
  return {...state, rows, redo: state.redo.slice(0, -1), undo: [...state.undo, state.rows], pending: null,
    selected: rows.some(r => r.uid === state.selected) ? state.selected : null};
}

// What a save will refuse, or null.
export function problem(rows, window) {
  if (!rows.length) return '还没有标任何工步';
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (r.start_s < window.start_s - 0.01 || r.end_s > window.end_s + 0.01) return `第 ${i + 1} 段超出本轮时间段`;
    if (i && r.start_s < rows[i - 1].end_s - 0.01) return `第 ${i + 1} 段与上一段重叠`;
  }
  return null;
}

export const payload = state => state.rows.map(strip);

const key = r => JSON.stringify([r.check, r.target ?? null, r2(r.start_s), r2(r.end_s), !!r.occluded, r.note || '']);
export function isDirty(state, saved) {
  const a = state.rows.map(key).sort(), b = (saved || []).map(key).sort();
  return a.length !== b.length || a.some((x, i) => x !== b[i]);
}

// Node of a row: the node of the same check and target, else the check's node without a target.
export function laneOf(nodes, row) {
  const exact = nodes.findIndex(n => n.check === row.check && (n.target ?? null) === (row.target ?? null));
  if (exact >= 0) return exact;
  return nodes.findIndex(n => n.check === row.check && (n.target ?? null) === null);
}

export function truthKey(e) {
  const tag = (e.target?.tagName || '').toUpperCase();
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(tag) || e.target?.isContentEditable) return null;
  const k = e.key.toLowerCase();
  if (e.ctrlKey || e.metaKey) {
    if (k === 'z' && !e.shiftKey) return 'undo';
    if (k === 'y' || (k === 'z' && e.shiftKey)) return 'redo';
    return null;
  }
  if (e.altKey) return null;
  if (e.key === 'Enter') return ['BUTTON', 'A'].includes(tag) ? null : 'mark';
  if (e.key === ',' || e.key === '<') return e.shiftKey ? 'nudge-back-1' : 'nudge-back';
  if (e.key === '.' || e.key === '>') return e.shiftKey ? 'nudge-on-1' : 'nudge-on';
  if (k === 's') return 'start-here';
  if (k === 'e') return 'end-here';
  if (k === 'r') return 'loop';
  if (e.key === 'Delete' || e.key === 'Backspace') return 'delete';
  if (e.key === 'Escape') return 'escape';
  return null;
}

export const TRUTH_KEYS = [['Enter', '“下一步”从播放位置开始；再按一次，在播放位置完成'], ['Esc', '取消正在标的一步／取消选中'],
  ['S / E', '选中段的开始／完成设为播放位置'], [', / .', '选中段的完成前移／后移 0.1 秒（加 Shift 为 1 秒）'],
  ['R', '循环播放选中段完成前 2 秒到后 1 秒'], ['Delete', '删除选中段（变回未标）'], ['Ctrl+Z / Ctrl+Y', '撤销／重做'],
  ['Ctrl + 滚轮', '时间轴放大／缩小（放大后 Shift + 滚轮左右移动）']];

// "命中/真值" per node from the server's comparison.
export function laneScore(compare, node) {
  const c = compare?.perCheck?.[node.check];
  if (!c) return null;
  return {matched: c.matched, truth: c.truth, missed: c.missed.length, occluded: c.missedOccluded.length, extra: c.extra.length,
    median: c.medianError_s};
}

// ── Hints ──

// The node expected next at t: the one after the last step started by t (recipe order), or null after the last.
export function nextNode(rows, nodes, t) {
  let last = -1;
  for (const r of rows) {
    if (r.start_s > t + 1e-6) break;
    const k = laneOf(nodes, r);
    if (k >= 0) last = k;
  }
  return last + 1 < nodes.length ? last + 1 : null;
}

// Nodes with no segment at all.
export const missingNodes = (rows, nodes) => nodes.map((_, i) => i).filter(i => !rows.some(r => laneOf(nodes, r) === i));

// Segments done before their prerequisites (recipe `requires`): a hint, saving is not blocked.
// 'all': every parent step completed earlier; 'same_target': on the same target (an unknown target matches any).
export function orderIssues(rows, recipe) {
  const requires = Object.fromEntries(recipe.cards.flatMap(c => c.checks).map(c => [c.id, c.requires || []]));
  const out = [];
  rows.forEach((r, i) => {
    const before = rows.slice(0, i);
    const missing = (requires[r.check] || []).flatMap(p => p.from.filter(parent => !before.some(b => b.check === parent
      && (p.scope !== 'same_target' || !b.target || !r.target || b.target === r.target))));
    if (missing.length) out.push({uid: r.uid, index: i, check: r.check, missing: [...new Set(missing)]});
  });
  return out;
}

// ── Timeline zoom: a view {start_s, end_s} inside the window, null for the whole window ──
const MIN_VIEW_S = 4;
const clampView = (start, span, window) => {
  const s = Math.min(Math.max(start, window.start_s), window.end_s - span);
  return {start_s: r2(s), end_s: r2(s + span)};
};
export const viewOf = (view, window) => view || {start_s: window.start_s, end_s: window.end_s};

// factor > 1 zooms in around time `at` (which stays where it is on screen).
export function zoomView(view, window, factor, at) {
  const v = viewOf(view, window), full = window.end_s - window.start_s, span = v.end_s - v.start_s;
  const next = Math.min(Math.max(span / factor, Math.min(MIN_VIEW_S, full)), full);
  if (next >= full - 1e-6) return null;
  const anchor = Math.min(Math.max(at ?? (v.start_s + v.end_s) / 2, v.start_s), v.end_s);
  return clampView(anchor - (anchor - v.start_s) * next / span, next, window);
}
export function panView(view, window, by) {
  if (!view) return null;
  return clampView(view.start_s + by, view.end_s - view.start_s, window);
}
// Keeps t on screen while playing: once it passes 95% of the view (or leaves it), it moves to 10%.
// The same view object comes back whenever it would not move (e.g. already at the window's end), so callers can
// redraw only on a real move.
export function followView(view, window, t) {
  if (!view) return null;
  const span = view.end_s - view.start_s;
  if (t >= view.start_s && t <= view.start_s + span * 0.95) return view;
  const next = clampView(t - span * 0.1, span, window);
  return next.start_s === view.start_s && next.end_s === view.end_s ? view : next;
}

// ── Unsaved edits kept in this browser ──
// A stored copy is offered again only when it was based on the version that is still the latest.
export function restorable(stored, versions) {
  if (!stored || !Array.isArray(stored.rows) || !stored.rows.length) return null;
  return (stored.basedOn ?? null) === (versions.at(-1) ?? null) ? stored : null;
}
