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

/** Depth of each check: 0 without prerequisites, else 1 + deepest prerequisite. */
export function depths(recipe) {
  const memo = {};
  const depth = (id, stack = new Set()) => {
    if (id in memo) return memo[id];
    if (stack.has(id)) return 0;   // cycles are reported by validation; layout still terminates
    stack.add(id);
    const check = findCheck(recipe, id);
    const parents = (check?.requires || []).flatMap(g => g.from).filter(p => findCheck(recipe, p));
    memo[id] = parents.length ? 1 + Math.max(...parents.map(p => depth(p, stack))) : 0;
    stack.delete(id);
    return memo[id];
  };
  for (const c of checksOf(recipe)) depth(c.id);
  return memo;
}

export const NODE_W = 230, NODE_H = 110, GAP_X = 70, GAP_Y = 26, BAND_GAP = 70;

/** Deterministic layout: each card is its own horizontal band, top to bottom in card order (so card frames
 *  never overlap); inside a band, x follows dependency depth relative to the card's shallowest check and
 *  checks of equal depth stack downwards. */
export function autoLayout(recipe) {
  const d = depths(recipe), nodes = {};
  let top = 0;
  for (const card of recipe.cards) {
    const rows = {}, base = Math.min(...card.checks.map(c => d[c.id]));
    for (const c of card.checks) {
      const column = d[c.id] - base;
      rows[column] = rows[column] || 0;
      nodes[c.id] = {x: column * (NODE_W + GAP_X), y: top + rows[column] * (NODE_H + GAP_Y)};
      rows[column] += 1;
    }
    const height = Math.max(1, ...Object.values(rows));
    top += height * (NODE_H + GAP_Y) - GAP_Y + BAND_GAP;
  }
  return nodes;
}

/** Positions for every check: saved layout where present, auto layout for the rest. */
export function positions(recipe, layout) {
  const auto = autoLayout(recipe), saved = layout?.nodes || {};
  return Object.fromEntries(checksOf(recipe).map(c => [c.id, saved[c.id] || auto[c.id]]));
}

/** Card frames around their checks' node boxes. */
export function cardFrames(recipe, nodePositions, pad = 18, title = 30) {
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
