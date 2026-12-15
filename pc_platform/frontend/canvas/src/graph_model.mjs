// Recipe ↔ flow graph, pure functions (no React): nodes are checks, groups are cards, edges are prerequisites.
// An edge A → B with scope 'all' | 'same_target' means B's `requires` lists A with that scope. Each check keeps
// at most one requirement group per scope, 'all' first — the form every published recipe already uses.
// Connection rules mirror sop_kernel.validate_plan; the server's validation stays authoritative.

export const SCOPES = ['all', 'same_target'];
export const SCOPE_NAMES = {all: '全部', same_target: '对应位置'};

export const checksOf = recipe => recipe.cards.flatMap(card => card.checks);
export const cardOf = (recipe, checkId) => recipe.cards.find(card => card.checks.some(c => c.id === checkId));
const findCheck = (recipe, id) => checksOf(recipe).find(c => c.id === id);

export function edgesOf(recipe) {
  const edges = [];
  for (const c of checksOf(recipe))
    for (const group of c.requires || [])
      for (const from of group.from) edges.push({id: `${from}->${c.id}`, source: from, target: c.id, scope: group.scope});
  return edges;
}

/** Rewrite one check's `requires` from its incoming edges (one group per scope, 'all' first). */
function setIncoming(check, incoming) {
  check.requires = SCOPES.map(scope => ({from: incoming.filter(e => e.scope === scope).map(e => e.source), scope}))
    .filter(group => group.from.length);
}

/** Normalized copy of every check's requires, for comparing two recipes' execution relations. */
export function relations(recipe) {
  return Object.fromEntries(checksOf(recipe).map(c => [c.id, SCOPES.map(scope =>
    (c.requires || []).filter(g => g.scope === scope).flatMap(g => g.from).sort())]));
}

const coverage = (check, binding) => check.requirement?.type === 'coverage' ? binding.roles?.[check.targets] || [] : [];

/** Does `from` (transitively) require `to`? With onlyAll, only through 'all' edges. */
function requiresTransitively(recipe, from, to, onlyAll = false, seen = new Set()) {
  if (from === to) return true;
  if (seen.has(from)) return false;
  seen.add(from);
  const check = findCheck(recipe, from);
  return (check?.requires || []).filter(g => !onlyAll || g.scope === 'all')
    .some(g => g.from.some(parent => requiresTransitively(recipe, parent, to, onlyAll, seen)));
}

/** Whether a prerequisite edge source → target with this scope is allowed: {ok, reason}. */
export function canConnect(recipe, binding, source, target, scope = 'all') {
  const child = findCheck(recipe, target), parent = findCheck(recipe, source);
  if (!child || !parent) return {ok: false, reason: '节点不存在'};
  if (source === target) return {ok: false, reason: '不能连到自己'};
  if (!SCOPES.includes(scope)) return {ok: false, reason: '未知的关联方式'};
  const existing = edgesOf(recipe).find(e => e.source === source && e.target === target);
  if (existing) return {ok: false, reason: existing.scope === scope ? '已有这条连线' : '已有连线，请在连线上修改关联方式'};
  if (requiresTransitively(recipe, source, target)) return {ok: false, reason: '会形成环路：前置关系不能互相依赖'};
  if (scope === 'same_target') return sameTargetCheck(recipe, binding, child, [...sameTargetParents(child), source]);
  return {ok: true};
}

const sameTargetParents = check => (check.requires || []).filter(g => g.scope === 'same_target').flatMap(g => g.from);

/** Kernel rule: every target of the child is a required target of exactly one same-position parent. */
function sameTargetCheck(recipe, binding, child, parents) {
  const targets = binding.roles?.[child.targets] || [];
  if (!targets.length) return {ok: false, reason: '该节点没有目标，不能用“对应位置”'};
  for (const p of parents)
    if (!coverage(findCheck(recipe, p), binding).some(t => targets.includes(t)))
      return {ok: false, reason: `前置节点 ${findCheck(recipe, p).title || p} 不覆盖本节点任何目标，“对应位置”会让前置失效，请用“全部”`};
  for (const t of targets) {
    const owners = parents.filter(p => coverage(findCheck(recipe, p), binding).includes(t));
    if (owners.length !== 1) {
      const name = binding.targetNames?.[t] || t;
      return {ok: false, reason: owners.length ? `目标 ${name} 同时属于多个“对应位置”前置节点` : `前置节点不覆盖目标 ${name}，不能用“对应位置”`};
    }
  }
  return {ok: true};
}

export function addEdge(recipe, source, target, scope) {
  const child = findCheck(recipe, target);
  setIncoming(child, [...edgesOf(recipe).filter(e => e.target === target), {source, target, scope}]);
}

export function removeEdge(recipe, source, target) {
  setIncoming(findCheck(recipe, target), edgesOf(recipe).filter(e => e.target === target && e.source !== source));
}

/** Change an edge's scope; returns {ok, reason} without changing anything when not allowed. */
export function setEdgeScope(recipe, binding, source, target, scope) {
  const trial = structuredClone(recipe);
  removeEdge(trial, source, target);
  const verdict = canConnect(trial, binding, source, target, scope);
  if (verdict.ok) {
    removeEdge(recipe, source, target);
    addEdge(recipe, source, target, scope);
  }
  return verdict;
}

/** Move a check into another card (the check keeps its id, so edges and layout stay). */
export function moveCheck(recipe, checkId, cardId) {
  const from = cardOf(recipe, checkId), to = recipe.cards.find(card => card.id === cardId);
  if (!from || !to || from === to) return false;
  if (from.checks.length === 1) return false;   // a card keeps at least one check
  const index = from.checks.findIndex(c => c.id === checkId);
  to.checks.push(...from.checks.splice(index, 1));
  return true;
}

/** Longest-path rank of each id over its parents (0 without parents); a cycle is cut where it closes, so layout
 *  still terminates (validation reports cycles). */
function longestPaths(ids, parentsOf) {
  const memo = {};
  const rank = (id, stack = new Set()) => {
    if (id in memo) return memo[id];
    if (stack.has(id)) return 0;
    stack.add(id);
    const parents = parentsOf(id);
    const value = parents.length ? 1 + Math.max(...parents.map(p => rank(p, stack))) : 0;
    stack.delete(id);
    return (memo[id] = value);
  };
  for (const id of ids) rank(id);
  return memo;
}

/** Depth of each check: 0 without prerequisites, else 1 + deepest prerequisite. */
export function depths(recipe) {
  return longestPaths(checksOf(recipe).map(c => c.id),
    id => (findCheck(recipe, id).requires || []).flatMap(g => g.from).filter(p => findCheck(recipe, p)));
}

export const NODE_W = 220, NODE_H = 96;
const STEP_GAP_X = 56, STEP_GAP_Y = 18, CARD_PAD = 16, CARD_HEAD = 34, CARD_GAP_X = 80, CARD_GAP_Y = 28;

const mean = values => values.reduce((a, b) => a + b, 0) / values.length;

/** Steps inside one card: columns by in-card dependency depth (left to right), each column centred vertically,
 *  ordered by where its in-card prerequisites sit. Positions are relative to the card's body. */
function cardBlock(card) {
  const ids = new Set(card.checks.map(c => c.id)), byId = Object.fromEntries(card.checks.map(c => [c.id, c]));
  const inCard = id => (byId[id].requires || []).flatMap(g => g.from).filter(p => ids.has(p));
  const depth = longestPaths([...ids], inCard), columns = [], row = {};
  for (const c of card.checks) (columns[depth[c.id]] ??= []).push(c.id);
  const used = columns.filter(Boolean);
  used.forEach((column, i) => {
    if (i) column.sort((a, b) => mean(inCard(a).map(p => row[p] ?? 0)) - mean(inCard(b).map(p => row[p] ?? 0)));
    column.forEach((id, j) => { row[id] = j; });
  });
  const tallest = Math.max(...used.map(column => column.length));
  const innerH = tallest * NODE_H + (tallest - 1) * STEP_GAP_Y, local = {};
  used.forEach((column, i) => {
    const top = (innerH - (column.length * NODE_H + (column.length - 1) * STEP_GAP_Y)) / 2;
    column.forEach((id, j) => { local[id] = {x: i * (NODE_W + STEP_GAP_X), y: top + j * (NODE_H + STEP_GAP_Y)}; });
  });
  return {local, w: used.length * NODE_W + (used.length - 1) * STEP_GAP_X + 2 * CARD_PAD, h: innerH + 2 * CARD_PAD + CARD_HEAD};
}

/** Deterministic left-to-right layout. Cards form columns by cross-card dependency depth, so a card sits right
 *  of every card it waits for and edges always run left to right. A card with no cross-card relation joins the
 *  column of the card before it (keeping reading order). Cards in a column stack downwards: the first column in
 *  card order, later ones aligned with their prerequisites, unrelated cards last. Each card moves right only as
 *  far as its prerequisites and the cards beside it require, so one wide card does not push everything away,
 *  and frames never overlap. */
export function autoLayout(recipe) {
  const cards = recipe.cards.filter(card => card.checks.length), home = {};
  for (const card of cards) for (const c of card.checks) home[c.id] = card.id;
  const parentsOf = card => card.checks.flatMap(c => (c.requires || []).flatMap(g => g.from));
  const waitsFor = Object.fromEntries(cards.map(card =>
    [card.id, [...new Set(parentsOf(card).map(p => home[p]).filter(p => p && p !== card.id))]]));
  const related = new Set(Object.entries(waitsFor).filter(([, ps]) => ps.length).flatMap(([id, ps]) => [id, ...ps]));
  const rank = longestPaths(cards.map(card => card.id), id => waitsFor[id]), columns = [], nodes = {}, boxes = {};
  let previous = 0;
  for (const card of cards) {
    const column = related.has(card.id) ? rank[card.id] : previous;
    previous = column;
    (columns[column] ??= []).push(card);
  }
  for (const [index, column] of columns.entries()) {
    if (!column) continue;
    const blocks = column.map(card => {
      const parents = parentsOf(card).filter(p => nodes[p] && home[p] !== card.id);
      return {card, block: cardBlock(card), wanted: parents.length ? mean(parents.map(p => nodes[p].y + NODE_H / 2)) : null};
    });
    if (index) blocks.sort((a, b) => (a.wanted ?? Infinity) - (b.wanted ?? Infinity));
    let cursor = 0;
    for (const {card, block, wanted} of blocks) {
      const top = wanted === null ? cursor : Math.max(cursor, wanted - CARD_HEAD - (block.h - CARD_HEAD) / 2);
      const beside = Object.entries(boxes).filter(([id, b]) => waitsFor[card.id].includes(id)
        || (b.y < top + block.h + CARD_GAP_Y && top < b.y + b.h + CARD_GAP_Y));
      const left = Math.max(0, ...beside.map(([, b]) => b.x + b.w + CARD_GAP_X));
      for (const c of card.checks)
        nodes[c.id] = {x: left + CARD_PAD + block.local[c.id].x, y: top + CARD_HEAD + CARD_PAD + block.local[c.id].y};
      boxes[card.id] = {x: left, y: top, w: block.w, h: block.h};
      cursor = top + block.h + CARD_GAP_Y;
    }
  }
  return nodes;
}

/** Positions for every check: saved layout where present, auto layout for the rest. */
export function positions(recipe, layout) {
  const auto = autoLayout(recipe), saved = layout?.nodes || {};
  return Object.fromEntries(checksOf(recipe).map(c => [c.id, saved[c.id] || auto[c.id]]));
}

/** Card frames around their checks' node boxes (a header strip on top for the card's title). */
export function cardFrames(recipe, nodePositions, pad = CARD_PAD, title = CARD_HEAD) {
  return recipe.cards.map(card => {
    const boxes = card.checks.map(c => nodePositions[c.id]).filter(Boolean);
    if (!boxes.length) return null;
    const x0 = Math.min(...boxes.map(b => b.x)) - pad, y0 = Math.min(...boxes.map(b => b.y)) - pad - title;
    const x1 = Math.max(...boxes.map(b => b.x + NODE_W)) + pad, y1 = Math.max(...boxes.map(b => b.y + NODE_H)) + pad;
    return {id: card.id, title: card.title, x: x0, y: y0, w: x1 - x0, h: y1 - y0};
  }).filter(Boolean);
}

/** The card whose frame contains a point (smallest frame first, so nested-looking overlaps pick the tighter one). */
export function cardAt(frames, point) {
  return [...frames].sort((a, b) => a.w * a.h - b.w * b.h)
    .find(f => point.x >= f.x && point.x <= f.x + f.w && point.y >= f.y && point.y <= f.y + f.h)?.id ?? null;
}

/** Everything a step waits for (up, transitively) and everything that waits for it (down), via any edge. */
export function lineage(recipe, id) {
  const edges = edgesOf(recipe), walk = (start, next) => {
    const seen = new Set(), stack = [start];
    while (stack.length) for (const n of next(stack.pop())) if (!seen.has(n) && n !== start) { seen.add(n); stack.push(n); }
    return seen;
  };
  return {up: walk(id, n => edges.filter(e => e.target === n).map(e => e.source)),
    down: walk(id, n => edges.filter(e => e.source === n).map(e => e.target))};
}

/** Advisory notes (never block publishing): manual-only by default, empty cards, redundant edges. */
export function graphHints(recipe) {
  const hints = [];
  for (const card of recipe.cards) if (!card.checks.length) hints.push({card: card.id, text: `卡片 ${card.title} 没有检查项`});
  for (const c of checksOf(recipe))
    if (!c.recognition && !(c.evidenceSources || []).includes('manual'))
      hints.push({check: c.id, text: `${c.title || c.id}：没有识别配置，只能人工确认`});
  for (const e of edgesOf(recipe)) {
    const trial = structuredClone(recipe);
    removeEdge(trial, e.source, e.target);
    // A same-position path does not imply the whole step is done, so only all-scope paths make an edge redundant.
    if (e.scope === 'all' && requiresTransitively(trial, e.target, e.source, true))
      hints.push({edge: e.id, text: `${e.source} → ${e.target} 可由其他连线推出，可以删去`});
  }
  return hints;
}
