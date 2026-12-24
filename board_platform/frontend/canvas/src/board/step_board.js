// Station screen without React: what to ask for now, what went wrong, and how everything fits the screen it is on.
// No recipe is assumed: step count, groups and picture shape all come in as data.
import {ISSUE_NAMES} from './api.js';
import {fieldOf, nodeKey} from './live_model.js';
import {nextHere} from './layout_model.js';

// steps ---------------------------------------------------------------------

// Nodes with the short title and recipe number of the station's step list ("4a 紧固接头" → 紧固接头 / 4a).
export function withTitles(nodes, steps) {
  const known = new Map((steps || []).map(s => [nodeKey({check: s.check, target: s.target ?? null}), s]));
  return nodes.map(n => {
    const title = known.get(nodeKey({check: n.check, target: n.target ?? null}))?.title;
    if (!title) return {...n, title: n.name || n.check, code: null};
    return {...n, title, code: n.name?.endsWith(title) ? n.name.slice(0, -title.length).trim() || null : null};
  });
}

// Names of the targets a step still needs. The kernel sends ids; an id without a name is never shown to an operator,
// so without `names` they are read from the kernel's own sentences, and left out when those do not settle it.
export function targetText(targets, node, names) {
  if (!targets?.length) return '';
  if (names && targets.every(t => names[t])) return targets.map(t => names[t]).join('、');
  const missing = /还缺 (.+)$/.exec(node?.reason || '')?.[1];
  if (missing && missing.split('、').length === targets.length) return missing;
  const all = /对 (.+?) (?:各做一次|做)「/.exec(node?.need || '')?.[1];
  return all && !all.startsWith('（') && all.split('、').length === targets.length ? all : '';
}

// What this screen asks for. `now`: the step under way, else the first one that may be done; `others`: may be done as
// well; `elsewhere`: names of the steps the kernel waits for when none of them is on this screen.
export function currentStep(snapshot, arranged) {
  const next = snapshot?.next || [];
  const {mine, elsewhere} = nextHere(next, arranged);
  const due = new Map(mine.map(n => [n.check, n]));
  const active = arranged.shown.filter(n => fieldOf(n) === 'active');
  const ready = arranged.shown.filter(n => due.has(n.check) && fieldOf(n) !== 'active');
  const [now = null, ...others] = [...active, ...ready];
  const away = new Map(arranged.away.map(n => [n.check, n.title || n.name]));
  return {now, doing: active.length > 0, others, targets: now ? due.get(now.check)?.targets || [] : [],
    elsewhere: elsewhere && !now ? [...new Set(next.map(n => away.get(n.check) || n.check))] : []};
}

// alerts --------------------------------------------------------------------

// "A：x", "A：y" → "A：x、y"
function joined(messages) {
  const list = [...new Set(messages.filter(Boolean))];
  if (list.length < 2) return list[0] || '';
  const head = list[0].slice(0, list[0].indexOf('：') + 1);
  return head && list.every(m => m.startsWith(head)) ? head + list.map(m => m.slice(head.length)).join('、') : list.join('；');
}

// One entry per step and kind of issue, newest first. Failed steps that belong to another screen are always listed.
// `skip`: steps whose problem is already spelled out elsewhere on the page.
export function alertList(alerts, arranged, skip = new Set()) {
  const nodes = new Map([...arranged.shown, ...arranged.away].map(n => [n.check, n]));
  const hidden = new Set(arranged.away.map(n => n.check)), found = new Map();
  for (const a of alerts) {
    if (skip.has(a.label)) continue;
    const key = [a.kind, a.label, a.target].join('|');
    if (!found.has(key)) found.set(key, {key, kind: ISSUE_NAMES[a.kind] || a.kind || '提醒', label: a.label, messages: [],
      name: nodes.get(a.label)?.title || nodes.get(a.label)?.name || null, away: hidden.has(a.label)});
    found.get(key).messages.push(a.message);
  }
  const listed = [...found.values()].map(({messages, ...a}) => ({...a, text: joined(messages)}));
  const told = new Set(listed.map(a => a.label));
  const strays = arranged.strays.filter(n => !told.has(n.check) && !skip.has(n.check)).map(n => ({
    key: nodeKey(n), kind: '未完成', label: n.check, name: n.title || n.name, away: true, text: n.reason || ''}));
  return [...strays, ...listed];
}

// screen --------------------------------------------------------------------

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Everything scales with the area of the screen, so a 4K wall screen reads like a 1080p one and a portrait one is not tiny.
export function screenUnit(width, height, kiosk) {
  const u = Math.sqrt(width * height / (1920 * 1080));
  return kiosk ? clamp(u, 0.66, 3) : clamp(u, 0.74, 1.15);
}

export const FLOW_WIDTH = 760, FOOT_PX = 80;   // narrower than this: one scrolling column. FOOT_PX: progress strip under the picture
export const DEFAULT_RATIO = 1224 / 1044;      // fallback aspect ratio before the first frame loads
export const defaultRatio = (rotation = 0) => (rotation % 180 ? 1 / DEFAULT_RATIO : DEFAULT_RATIO);

// Where the picture and the accordion go: picture left ("wide") or on top ("tall"), none ("off"), or one scrolling column
// ("flow"). `ratio` is the picture's width / height as shown; the picture is never cropped or stretched.
export function stagePlan({width, height, ratio, video, unit}) {
  const foot = Math.round(Math.max(48, FOOT_PX * unit)), side = video === 'side';
  if (width < FLOW_WIDTH) return {mode: video === 'off' ? 'flow-off' : 'flow', foot};
  if (video === 'off') return {mode: 'off', foot};
  if (height > width) return {mode: 'tall', foot, videoH: Math.round(Math.min(height * (side ? 0.32 : 0.48), width / ratio))};
  // Wide pictures (16:9) may take a little more room, or a large part of their column would stay empty.
  const share = side ? 0.36 : ratio > 1.45 ? 0.66 : 0.61;
  return {mode: 'wide', foot, videoW: Math.round(Math.min(width * share, (height - foot) * ratio))};
}

// accordion -----------------------------------------------------------------

// Sizes at 1080p; station.css (.ac-*) uses the same numbers.
export const ACC = {gap: 12, pad: 28, head: 34, inner: 12, names: 32, cell: 44, rowGap: 8, tuck: 60, stripMax: 132, rowMax: 150,
  row1Max: 210, oneMax: 96, tile: 108, caption: 28};
export const ACC_COLS = 3, STRIP_MAX = 8;
// From roomy to tight; the first level that fits is used. strip: height of the key frames of a folded group (0: tiny ones in
// its head line); names: what a group not begun shows; row: smallest height of a step in the current group; tuck: finished
// steps of the current group shrink to a strip.
const LEVELS = [{strip: 84, names: 'line', row: 96}, {strip: 84, names: null, row: 80}, {strip: 60, names: null, row: 66},
  {strip: 0, names: null, row: 56}, {strip: 0, names: null, row: 56, tuck: true}];

// How each group is drawn and how high its parts are, from the height that is really left.
// groups: [{id, nodes: [{key, field, frame}]}]; `current`: key of the step in hand; `picked`: ids of groups opened by hand.
// kinds: now = current group, a row per step; grid = opened; row = a single step; strip = folded, key frames in view;
// names = not begun. `one`: head height of a finished single step, its key frame included. The current group never folds, and `scroll` is true only when the tightest level does not fit.
export function accordionPlan({height, groups, current = null, picked = new Set(), unit = 1}) {
  const A = Object.fromEntries(Object.entries(ACC).map(([k, v]) => [k, v * unit]));
  const room = height - 5 * unit, line = A.pad + A.head;   // 5: borders and rounding
  const isNow = g => Boolean(current) && g.nodes.some(n => n.key === current);
  const begun = g => g.nodes.some(n => n.frame || n.field !== 'todo');
  const kind = g => (isNow(g) ? 'now' : g.nodes.length === 1 ? 'row' : picked.has(g.id) || groups.length === 1 ? 'grid' :
    begun(g) ? 'strip' : 'names');
  const kinds = new Map(groups.map(g => [g.id, kind(g)])), now = groups.find(isNow);
  const tuckable = now ? now.nodes.filter(n => n.key !== current && n.field === 'done').length : 0;
  const block = (count, h) => { const rows = Math.ceil(count / ACC_COLS); return A.inner + rows * h + (rows - 1) * A.rowGap; };
  const fixed = lv => groups.reduce((sum, g) => sum + {
    now: () => (g.nodes.length > 1 ? line + A.inner : A.pad) + (lv.tuck && tuckable ? A.inner + A.tuck : 0),
    row: () => line,
    grid: () => line + block(g.nodes.length, A.tile + A.caption),
    strip: () => line + (lv.strip ? A.inner + lv.strip * unit : 0),
    names: () => line + (lv.names === 'cells' ? block(g.nodes.length, A.cell) : lv.names ? A.names : 0),
  }[kinds.get(g.id)](), Math.max(0, groups.length - 1) * A.gap);
  const rowsOf = lv => (now ? now.nodes.length - (lv.tuck ? tuckable : 0) : 0);
  const need = lv => fixed(lv) + rowsOf(lv) * lv.row * unit + Math.max(0, rowsOf(lv) - 1) * A.rowGap;
  const levels = now ? LEVELS : [{...LEVELS[0], names: 'cells'}, ...LEVELS];
  const level = levels.find(lv => need(lv) <= room) || levels[levels.length - 1];
  const n = rowsOf(level), spare = room - fixed(level) - Math.max(0, n - 1) * A.rowGap;
  const ones = groups.filter(g => kinds.get(g.id) === 'row' && begun(g)).length;
  // The rows leave a little for the key frames of finished single steps, which start out very small.
  const row = n ? Math.max(level.row * unit, Math.min(n < 3 ? A.row1Max : A.rowMax, (spare - ones * 26 * unit) / n)) : 0;
  // Height the current group does not use makes the folded key frames larger; after a cycle they fill the whole column.
  const strips = level.strip ? [...kinds.values()].filter(k => k === 'strip').length : 0;
  const more = Math.max(0, spare - n * row) / Math.max(1, strips + ones);
  const strip = level.strip ? Math.min(A.stripMax, level.strip * unit + more) : 0;
  return {kinds, row: Math.floor(row), strip: Math.floor(strip), one: Math.floor(Math.min(A.oneMax, A.head + more)), names: level.names,
    tuck: Boolean(level.tuck) && tuckable > 0, scroll: need(level) > room};
}

// A folded group shows at most 8 key frames; with more steps the last place says "+N". Steps that need attention
// or were passed over are kept.
export function stripNodes(nodes, max = STRIP_MAX) {
  if (nodes.length <= max) return {shown: nodes, more: 0};
  const last = nodes.findLastIndex(n => n.field === 'done');
  const urgent = nodes.filter(n => n.field === 'failed' || n.field === 'confirm'), skipped = nodes.filter((n, i) => n.field === 'todo' && i < last);
  const keep = new Set([...urgent, ...skipped].slice(0, max - 1));
  for (const n of nodes) if (keep.size < max - 1) keep.add(n);
  return {shown: nodes.filter(n => keep.has(n)), more: nodes.length - keep.size};
}
