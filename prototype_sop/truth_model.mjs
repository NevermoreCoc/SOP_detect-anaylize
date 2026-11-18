// Editing a truth timeline on the replay page: pure state changes with undo, no DOM.
// A truth timeline is one track of contiguous rows {check, target, start_s, end_s, occluded, note, checked?} covering the
// run's window. A step's row runs from the previous completion to its own; check may also be 'idle' or 'off_sop'.
// The row operations (normalize, splitAt, setBoundary, setStep, removeRow, problem) follow EricPomerantz/SOP
// web/src/timelineEdit.ts at commit 3f004fd, adapted to rows with targets and repeated steps.

export const RESERVED = {idle: '空闲（无人操作）', off_sop: '非SOP动作'};
const MIN_LEN = 0.05;
const JOIN = 0.01;
const r2 = t => Math.round(t * 100) / 100;
let uidSeq = 0;
const withUid = row => ({...row, uid: row.uid ?? `t${++uidSeq}`});
const strip = ({uid, ...row}) => row;
const blank = row => ({target: null, occluded: false, note: '', ...row});

// Contiguous rows from the window start to its end: zero-length rows go, back-to-back idle (or off-SOP) rows
// without notes become one, each row starts where the previous one ends. Repeated steps stay separate rows.
export function normalize(rows, window) {
  const out = [];
  for (const row of [...rows].sort((a, b) => a.start_s - b.start_s || a.end_s - b.end_s)) {
    if (row.end_s - row.start_s <= 0.005) continue;
    const last = out.at(-1);
    if (last && last.check === row.check && RESERVED[row.check] && !last.note && !row.note) { last.end_s = row.end_s; continue; }
    const clean = {...row, start_s: r2(row.start_s), end_s: r2(row.end_s)};
    if (RESERVED[clean.check]) Object.assign(clean, {target: null, occluded: false});
    out.push(clean);
  }
  if (!out.length) return out;
  out[0].start_s = r2(window.start_s);
  for (let i = 1; i < out.length; i++) out[i].start_s = out[i - 1].end_s;
  out.at(-1).end_s = r2(window.end_s);
  return out;
}

export function createEditor(rows = [], window = null) {
  const list = rows.map(r => withUid(blank(r)));
  return {rows: window ? normalize(list, window) : list, selected: null, undo: [], redo: []};
}

function commit(state, rows, extra = {}) {
  const selected = extra.selected !== undefined ? extra.selected : state.selected;
  return {...state, ...extra, rows, selected: rows.some(r => r.uid === selected) ? selected : null,
    undo: [...state.undo, state.rows].slice(-200), redo: []};
}

export function rowIndexAt(rows, t) {
  const i = rows.findIndex(r => t >= r.start_s && t < r.end_s);
  return i >= 0 ? i : rows.length - 1;
}

// From t on, until the end of the row under it, the work is `label` (a step starts, or idle, or off-SOP).
export function startHere(state, label, t, window) {
  if (!state.rows.length) return state;
  const i = rowIndexAt(state.rows, t), row = state.rows[i];
  const at = r2(Math.min(Math.max(t, row.start_s), row.end_s));
  const added = withUid(blank({check: label.check, target: label.target ?? null, start_s: at, end_s: row.end_s}));
  const parts = at - row.start_s > MIN_LEN ? [{...row, end_s: at}, added] : [{...added, start_s: row.start_s}];
  const rows = normalize([...state.rows.slice(0, i), ...parts, ...state.rows.slice(i + 1)], window);
  const kept = rows.find(r => r.uid === added.uid) ? added.uid : rows[rowIndexAt(rows, at)]?.uid;
  return commit(state, rows, {selected: kept});
}

// The work up to t was `label`: the row under t is cut there and its first part becomes that step, done at t
// (marked as checked: the person saw it happen). Nothing changes when t sits on the row's own start.
export function completeHere(state, label, t, window) {
  if (!state.rows.length) return state;
  const i = rowIndexAt(state.rows, t), row = state.rows[i];
  const at = r2(Math.min(Math.max(t, row.start_s), row.end_s));
  if (at - row.start_s < MIN_LEN) return state;
  const done = withUid(blank({check: label.check, target: label.target ?? null, start_s: row.start_s, end_s: at, checked: true}));
  const parts = row.end_s - at > MIN_LEN ? [done, {...row, start_s: at}] : [{...done, end_s: row.end_s}];
  const rows = normalize([...state.rows.slice(0, i), ...parts, ...state.rows.slice(i + 1)], window);
  return commit(state, rows, {selected: null});
}

// The whole track replaced (another draft), as one undoable step.
export function replaceAll(state, rows, window) {
  return commit(state, normalize(rows.map(r => withUid(blank(r))), window), {selected: null});
}

// Move the boundary between row i and row i + 1 (both keep at least MIN_LEN).
function withBoundary(rows, i, t) {
  if (i < 0 || i >= rows.length - 1) return rows;
  const at = r2(Math.min(Math.max(t, rows[i].start_s + MIN_LEN), rows[i + 1].end_s - MIN_LEN));
  return rows.map((r, j) => (j === i ? {...r, end_s: at} : j === i + 1 ? {...r, start_s: at} : r));
}
// A row's start is the previous row's completion; its end is its own completion.
const boundaryOf = (rows, uid, edge) => rows.findIndex(r => r.uid === uid) - (edge === 'start' ? 1 : 0);

export function moveEdge(state, uid, edge, t) {
  const rows = withBoundary(state.rows, boundaryOf(state.rows, uid, edge), t);
  return rows === state.rows ? state : commit(state, rows);
}
// Live drag: replace without history; `finishDrag` records the whole drag as one step.
export function dragEdge(state, uid, edge, t) {
  return {...state, rows: withBoundary(state.rows, boundaryOf(state.rows, uid, edge), t)};
}
export function finishDrag(state, before) {
  return before === state.rows ? state : {...state, undo: [...state.undo, before].slice(-200), redo: []};
}

export function setLabel(state, uid, label, window) {
  const rows = normalize(state.rows.map(r => (r.uid === uid ? {...r, check: label.check, target: label.target ?? null} : r)), window);
  return commit(state, rows);
}
export function setFields(state, uid, fields) {
  return commit(state, state.rows.map(r => (r.uid === uid ? {...r, ...fields} : r)));
}

// Row goes; the row before takes its time (the row after, for the first).
export function removeRow(state, uid, window) {
  const i = state.rows.findIndex(r => r.uid === uid);
  if (i < 0 || state.rows.length <= 1) return state;
  const rows = state.rows.map(r => ({...r}));
  if (i > 0) rows[i - 1].end_s = rows[i].end_s; else rows[1].start_s = rows[0].start_s;
  rows.splice(i, 1);
  return commit(state, normalize(rows, window), {selected: null});
}

export function undo(state) {
  if (!state.undo.length) return state;
  const rows = state.undo.at(-1);
  return {...state, rows, undo: state.undo.slice(0, -1), redo: [...state.redo, state.rows],
    selected: rows.some(r => r.uid === state.selected) ? state.selected : null};
}
export function redo(state) {
  if (!state.redo.length) return state;
  const rows = state.redo.at(-1);
  return {...state, rows, redo: state.redo.slice(0, -1), undo: [...state.undo, state.rows],
    selected: rows.some(r => r.uid === state.selected) ? state.selected : null};
}

// Saved rows of this window, with stretches nobody has reviewed yet filled from the draft.
export function fillGaps(rows, draft, window) {
  const sorted = [...rows].sort((a, b) => a.start_s - b.start_s);
  const out = [];
  let at = window.start_s;
  const fill = (a, b) => {
    for (const d of draft) {
      const s = Math.max(d.start_s, a), e = Math.min(d.end_s, b);
      if (e - s > 0.005) out.push({...d, start_s: s, end_s: e});
    }
  };
  for (const r of sorted) {
    if (r.start_s > at + JOIN) fill(at, r.start_s);
    out.push(r);
    at = Math.max(at, r.end_s);
  }
  if (window.end_s > at + JOIN) fill(at, window.end_s);
  return out;
}

// What a save will refuse, or null.
export function problem(rows, window) {
  if (!rows.length) return '时间线是空的';
  if (Math.abs(rows[0].start_s - window.start_s) > JOIN) return `第一段须从 ${window.start_s} 秒开始`;
  for (let i = 1; i < rows.length; i++) if (Math.abs(rows[i].start_s - rows[i - 1].end_s) > JOIN) return `第 ${i + 1} 段前有空档`;
  if (Math.abs(rows.at(-1).end_s - window.end_s) > JOIN) return `最后一段须到 ${window.end_s} 秒结束`;
  return null;
}

export const payload = state => state.rows.map(strip).map(({checked, ...r}) => (checked ? {...r, checked} : r));

const key = r => JSON.stringify([r.check, r.target ?? null, r2(r.start_s), r2(r.end_s), !!r.occluded, r.note || '', !!r.checked]);
export function isDirty(state, saved) {
  const a = state.rows.map(key).sort(), b = (saved || []).map(key).sort();
  return a.length !== b.length || a.some((x, i) => x !== b[i]);
}

// Lane of a row: 'idle' / 'off_sop', else the node of the same check and target (or the check's first node).
export function laneOf(nodes, row) {
  if (RESERVED[row.check]) return row.check;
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
  if (e.key === 'Enter') return ['BUTTON', 'A'].includes(tag) ? null : 'complete-next';
  if (e.key === ',' || e.key === '<') return e.shiftKey ? 'nudge-back-1' : 'nudge-back';
  if (e.key === '.' || e.key === '>') return e.shiftKey ? 'nudge-on-1' : 'nudge-on';
  if (k === 'e') return 'end-here';
  if (k === 'c') return 'check-next';
  if (k === 'r') return 'loop';
  if (k === 'i') return 'start';
  if (k === 'n') return 'idle';
  if (k === 'x') return 'off_sop';
  if (e.key === 'Delete' || e.key === 'Backspace') return 'delete';
  if (e.key === 'Escape') return 'escape';
  return null;
}

export const TRUTH_KEYS = [['Enter', '下一步在播放位置完成（按工艺顺序，可先在“下一步”里改）'],
  ['E', '选中段的完成时刻设为播放位置'], [', / .', '选中段的完成时刻前移／后移 0.1 秒（加 Shift 为 1 秒）'],
  ['C', '选中段标为已核对，并跳到下一段'], ['R', '循环核对：反复播放选中段完成时刻前 2 秒到后 1 秒'],
  ['I', '选中的工步从播放位置开始（上一段在此完成）'], ['N', '空闲从播放位置开始'], ['X', '非SOP动作从播放位置开始'],
  ['Delete', '删除选中段，时间并入前一段'], ['Esc', '取消选中'], ['Ctrl+Z / Ctrl+Y', '撤销／重做'],
  ['Ctrl + 滚轮', '时间轴放大／缩小（放大后 Shift + 滚轮左右移动）']];

// "命中/真值" per lane from the server's comparison.
export function laneScore(compare, node) {
  const c = compare?.perCheck?.[node.check];
  if (!c) return null;
  return {matched: c.matched, truth: c.truth, missed: c.missed.length, occluded: c.missedOccluded.length, extra: c.extra.length,
    median: c.medianError_s};
}

// ── Marking while watching, review progress and hints ──

// The node expected next at t: the one after the last step completed by t (recipe order), or null after the last.
export function nextNode(rows, nodes, t) {
  let last = -1;
  for (const r of rows) {
    if (r.end_s > t + 1e-6) break;
    if (!RESERVED[r.check]) { const k = laneOf(nodes, r); if (k >= 0) last = k; }
  }
  return last + 1 < nodes.length ? last + 1 : null;
}

export const rowAfter = (rows, uid) => rows[rows.findIndex(r => r.uid === uid) + 1] ?? null;
export const progress = rows => ({checked: rows.filter(r => r.checked).length, total: rows.length});

// Nodes with no segment at all.
export const missingNodes = (rows, nodes) => nodes.map((_, i) => i).filter(i => !rows.some(r => laneOf(nodes, r) === i));

// Segments done before their prerequisites (recipe `requires`): a hint, saving is not blocked.
// 'all': every parent step completed earlier; 'same_target': on the same target (an unknown target matches any).
export function orderIssues(rows, recipe) {
  const requires = Object.fromEntries(recipe.cards.flatMap(c => c.checks).map(c => [c.id, c.requires || []]));
  const out = [];
  rows.forEach((r, i) => {
    if (RESERVED[r.check]) return;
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
export function followView(view, window, t) {
  if (!view) return null;
  const span = view.end_s - view.start_s;
  if (t >= view.start_s && t <= view.start_s + span * 0.95) return view;
  return clampView(t - span * 0.1, span, window);
}

// ── Unsaved edits kept in this browser ──
// A stored copy is offered again only when it was based on the version that is still the latest.
export function restorable(stored, versions) {
  if (!stored || !Array.isArray(stored.rows) || !stored.rows.length) return null;
  return (stored.basedOn ?? null) === (versions.at(-1) ?? null) ? stored : null;
}
