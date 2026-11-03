// Editing reviewed step timelines (truth) on the replay page: pure state changes with undo, no DOM.
// A row is one occurrence of a check's action: {check, target, start_s, end_s, occluded, note}.

export const MIN_LEN = 0.1;
const r2 = t => Math.round(t * 100) / 100;
let uidSeq = 0;
const withUid = row => ({...row, uid: row.uid ?? `t${++uidSeq}`});
const strip = ({uid, ...row}) => row;

export function createEditor(rows = []) {
  return {rows: rows.map(r => withUid({target: null, occluded: false, note: '', ...r})), selected: null, pending: null, undo: [], redo: []};
}

// Every change goes through here so it can be undone; selection and the pending mark are not history.
function commit(state, rows, extra = {}) {
  return {...state, ...extra, rows, undo: [...state.undo, state.rows].slice(-200), redo: []};
}

export function clampRow(row, window) {
  let start = Math.max(window.start_s, Math.min(row.start_s, window.end_s - MIN_LEN));
  let end = Math.min(window.end_s, Math.max(row.end_s, start + MIN_LEN));
  return {...row, start_s: r2(start), end_s: r2(end)};
}

// Move one edge without crossing the other one.
export function setEdge(row, edge, t, window) {
  if (edge === 'start') return {...row, start_s: r2(Math.max(window.start_s, Math.min(t, row.end_s - MIN_LEN)))};
  return {...row, end_s: r2(Math.min(window.end_s, Math.max(t, row.start_s + MIN_LEN)))};
}

export function addRow(state, row, window) {
  const added = withUid(clampRow({target: null, occluded: false, note: '', ...row}, window));
  return commit(state, [...state.rows, added], {selected: added.uid, pending: null});
}

export function updateRow(state, uid, changes, window) {
  const rows = state.rows.map(r => (r.uid === uid ? clampRow({...r, ...changes}, window) : r));
  return commit(state, rows);
}

// Live drag: replace without history; `finishDrag` records the whole drag as one step.
export function dragEdge(state, uid, edge, t, window) {
  return {...state, rows: state.rows.map(r => (r.uid === uid ? setEdge(r, edge, t, window) : r))};
}
export function finishDrag(state, before) {
  return before === state.rows ? state : {...state, undo: [...state.undo, before].slice(-200), redo: []};
}

export function removeRow(state, uid) {
  if (!state.rows.some(r => r.uid === uid)) return state;
  return commit(state, state.rows.filter(r => r.uid !== uid), {selected: state.selected === uid ? null : state.selected});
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

// "I" at the playhead: move the selected row's start there, or start a new row on the lane.
export function markIn(state, lane, t, window) {
  const row = state.rows.find(r => r.uid === state.selected);
  if (row) return updateRow(state, row.uid, {start_s: Math.min(t, row.end_s - MIN_LEN)}, window);
  if (!lane) return state;
  return {...state, pending: {check: lane.check, target: lane.target ?? null, t: r2(t)}};
}

// "O" at the playhead: move the selected row's end there, or finish the row started with "I".
export function markOut(state, lane, t, window) {
  const row = state.rows.find(r => r.uid === state.selected);
  if (row) return updateRow(state, row.uid, {end_s: Math.max(t, row.start_s + MIN_LEN)}, window);
  const p = state.pending;
  if (!p || !lane || p.check !== lane.check || (p.target ?? null) !== (lane.target ?? null)) return state;
  const [a, b] = p.t <= t ? [p.t, t] : [t, p.t];
  return addRow(state, {check: p.check, target: p.target, start_s: a, end_s: Math.max(b, a + MIN_LEN)}, window);
}

export const payload = state => state.rows.map(strip);

const key = r => JSON.stringify([r.check, r.target ?? null, r2(r.start_s), r2(r.end_s), !!r.occluded, r.note || '']);
export function isDirty(state, saved) {
  const a = state.rows.map(key).sort(), b = (saved || []).map(key).sort();
  return a.length !== b.length || a.some((x, i) => x !== b[i]);
}

// Which lane a row belongs to: the node of the same check and target, else the check's first node.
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
  if (k === 'i') return 'in';
  if (k === 'o') return 'out';
  if (e.key === 'Delete' || e.key === 'Backspace') return 'delete';
  if (e.key === 'Escape') return 'escape';
  return null;
}

export const TRUTH_KEYS = [['I', '在播放位置设开始（选中条时改开始）'], ['O', '在播放位置设结束，与 I 配对新增一条'],
  ['Delete', '删除选中的真值条'], ['Esc', '取消选中或未完成的开始'], ['Ctrl+Z / Ctrl+Y', '撤销／重做']];

// "命中/真值" per lane from the server's comparison.
export function laneScore(compare, node) {
  const c = compare?.perCheck?.[node.check];
  if (!c) return null;
  return {matched: c.matched, truth: c.truth, missed: c.missed.length, occluded: c.missedOccluded.length, extra: c.extra.length};
}
