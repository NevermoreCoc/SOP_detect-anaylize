// node --test: recipe ↔ graph conversion, connection rules (same cases as the kernel test), layout and hints.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {fileURLToPath} from 'node:url';
import {addEdge, autoLayout, canConnect, cardAt, cardFrames, checksOf, depths, edgesOf, graphHints, lineage, moveCheck,
  positions, relations, removeEdge, setEdgeScope} from '../src/graph_model.mjs';

const root = new URL('../../../backend/app/', import.meta.url);
const load = (kind, id, version) => JSON.parse(readFileSync(fileURLToPath(new URL(`${kind}/${id}/v${version}.json`, root)), 'utf8'));
const cases = JSON.parse(readFileSync(fileURLToPath(new URL('./connect_cases.json', import.meta.url)), 'utf8'));
const recipe = () => load('recipes', ...cases.recipe);
const binding = load('bindings', ...cases.binding);
const requiresOf = r => Object.fromEntries(checksOf(r).map(c => [c.id, c.requires || []]));

test('published recipes survive edges → requires unchanged', () => {
  for (const [id, version] of [['oil-tank', 4], ['cover', 2]]) {
    const original = load('recipes', id, version), rebuilt = structuredClone(original);
    for (const c of checksOf(rebuilt)) c.requires = [];
    for (const e of edgesOf(original)) addEdge(rebuilt, e.source, e.target, e.scope);
    assert.deepEqual(requiresOf(rebuilt), Object.fromEntries(checksOf(original).map(c => [c.id, c.requires || []])));
  }
});

test('connection rules agree with the kernel cases', () => {
  for (const c of cases.cases) {
    const verdict = canConnect(recipe(), binding, c.source, c.target, c.scope);
    assert.equal(verdict.ok, c.ok, `${c.source} → ${c.target} (${c.scope}): ${verdict.reason || ''}`);
  }
});

test('self, duplicate and missing connections are refused with a reason', () => {
  const r = recipe();
  assert.equal(canConnect(r, binding, 'dip', 'dip').reason, '不能连到自己');
  assert.equal(canConnect(r, binding, 'dip', 'mark-couplings', 'all').reason, '已有这条连线');
  assert.equal(canConnect(r, binding, 'dip', 'mark-couplings', 'same_target').reason, '已有连线，请在连线上修改关联方式');
  assert.equal(canConnect(r, binding, 'nope', 'dip').reason, '节点不存在');
});

test('adding, removing and re-scoping edges rewrite requires in normalized form', () => {
  const r = recipe();
  addEdge(r, 'air-mount', 'wipe-seal', 'all');
  assert.deepEqual(checksOf(r).find(c => c.id === 'wipe-seal').requires, [{from: ['wet-pad', 'air-mount'], scope: 'all'}]);
  removeEdge(r, 'wet-pad', 'wipe-seal');
  assert.deepEqual(checksOf(r).find(c => c.id === 'wipe-seal').requires, [{from: ['air-mount'], scope: 'all'}]);
  const refused = setEdgeScope(r, binding, 'dip', 'mark-couplings', 'same_target');
  assert.equal(refused.ok, false);
  assert.deepEqual(relations(r)['mark-couplings'], [['dip'], ['tighten-couplings']]);   // unchanged
  assert.equal(setEdgeScope(r, binding, 'tighten-couplings', 'mark-couplings', 'all').ok, true);
  assert.deepEqual(checksOf(r).find(c => c.id === 'mark-couplings').requires, [{from: ['dip', 'tighten-couplings'], scope: 'all'}]);
});

test('layout is layered by dependency depth and deterministic', () => {
  const r = recipe(), d = depths(r);
  assert.deepEqual([d['wet-pad'], d['wipe-seal'], d['install-seal'], d['mark-couplings']], [0, 1, 2, 2]);
  assert.deepEqual(autoLayout(r), autoLayout(recipe()));
  const placed = positions(r, {nodes: {dip: {x: 5, y: 7}, ghost: {x: 1, y: 1}}});
  assert.deepEqual(placed.dip, {x: 5, y: 7});
  assert.equal(Object.keys(placed).length, 13);
});

test('auto layout runs left to right: every edge points right and card frames never overlap', () => {
  for (const [id, version] of [['oil-tank', 4], ['cover', 2]]) {
    const r = load('recipes', id, version), placed = autoLayout(r), frames = cardFrames(r, placed);
    for (const e of edgesOf(r)) assert.ok(placed[e.target].x > placed[e.source].x, `${e.id} 不是从左往右`);
    for (const a of frames) for (const b of frames)
      if (a !== b) assert.ok(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y, `${a.id} 与 ${b.id} 的分组框重叠`);
  }
  const frames = Object.fromEntries(cardFrames(recipe(), autoLayout(recipe())).map(f => [f.id, f]));
  assert.equal(frames['install-nuts'].y, frames['install-couplings'].y, 'a card lines up with the card it waits for');
  assert.ok(frames.mark.x < frames.seal.x + frames.seal.w, 'one wide unrelated card does not push later columns away');
});

test('card frames contain their checks and identify drop targets', () => {
  const r = recipe(), frames = cardFrames(r, positions(r, null));
  const mark = frames.find(f => f.id === 'mark'), dip = positions(r, null).dip;
  assert.equal(cardAt(frames, {x: dip.x + 10, y: dip.y + 10}), 'mark');
  assert.ok(mark.w > 0 && mark.h > 0);
  assert.equal(cardAt(frames, {x: -9999, y: -9999}), null);
});

test('moving a check keeps its id and never empties a card', () => {
  const r = recipe();
  assert.equal(moveCheck(r, 'air-mount', 'mark'), true);
  assert.ok(r.cards.find(c => c.id === 'mark').checks.some(c => c.id === 'air-mount'));
  assert.equal(moveCheck(r, 'inspect-body', 'mark'), false);   // the only check of its card
});

test('hints: manual-only by default and redundant all-scope edges', () => {
  const r = recipe();
  assert.ok(graphHints(r).some(h => h.check === 'inspect-body'));
  assert.ok(!graphHints(r).some(h => h.check === 'mark-indicator'));   // manual-only is intended
  addEdge(r, 'wet-pad', 'install-seal', 'all');   // already implied by wet-pad → wipe-seal → install-seal
  assert.ok(graphHints(r).some(h => h.edge === 'wet-pad->install-seal'));
  assert.ok(!graphHints(recipe()).some(h => h.edge));
});

test('lineage: what a step waits for and what waits for it', () => {
  const sorted = set => [...set].sort();
  const tighten = lineage(recipe(), 'tighten-couplings');
  assert.deepEqual(sorted(tighten.up), ['install-couplings']);
  assert.deepEqual(sorted(tighten.down), ['mark-couplings']);
  assert.deepEqual(sorted(lineage(recipe(), 'install-seal').up), ['air-mount', 'wet-pad', 'wipe-seal']);
  assert.deepEqual(sorted(lineage(recipe(), 'inspect-body').up), []);
  const looped = recipe();
  addEdge(looped, 'mark-couplings', 'install-couplings', 'all');   // a cycle (validation refuses it) still terminates
  assert.ok(lineage(looped, 'install-couplings').up.has('dip'));
});
