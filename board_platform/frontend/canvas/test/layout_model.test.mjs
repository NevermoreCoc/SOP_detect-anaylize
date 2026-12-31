import test from 'node:test';
import assert from 'node:assert/strict';
import {addGroup, arrange, groupState, layoutErrors, layoutOf, moveGroup, moveStep, nextHere, removeGroup,
  renameGroup} from '../src/board/layout_model.js';

const node = (check, field = 'todo', target = null) => ({check, target, field, name: check});
const layout = {custom: true, video: 'main', hidden: ['d'],
  groups: [{id: 'g1', title: '甲', steps: ['b', 'a']}, {id: 'g2', title: '乙', steps: ['c']}]};

test('nodes follow the layout order, whatever their number', () => {
  const r = arrange(layout, [node('a', 'done'), node('b', 'active'), node('c'), node('d')]);
  assert.deepEqual(r.groups.map(g => [g.id, g.state, g.done, g.nodes.map(n => n.check)]),
    [['g1', 'active', 1, ['b', 'a']], ['g2', 'todo', 0, ['c']]]);
  assert.deepEqual([r.done, r.total, r.away.length, r.strays.length], [1, 3, 1, 0]);
  const many = Array.from({length: 40}, (_, i) => node(`s${i}`));
  assert.equal(arrange(layoutOf({steps: many}), many).total, 40);
  assert.equal(arrange(layoutOf({steps: []}), []).groups.length, 0);
});

test('several targets of one step stay together in target order', () => {
  const r = arrange(layout, [node('a', 'done', 'A'), node('a', 'todo', 'B')]);
  assert.deepEqual(r.groups[0].nodes.map(n => n.target), ['A', 'B']);
  assert.equal(r.groups[0].state, 'partial');
});

test('a failed step of another screen still surfaces; an unknown step is never lost', () => {
  const r = arrange(layout, [node('d', 'failed'), node('new')]);
  assert.deepEqual(r.strays.map(n => n.check), ['d']);
  assert.deepEqual(r.groups.map(g => g.id), ['other']);
});

test('group state puts trouble first', () => {
  const s = (...f) => groupState(f.map((x, i) => node(`${i}`, x)));
  assert.equal(s('done', 'failed', 'active'), 'failed');
  assert.equal(s('done', 'confirm', 'active'), 'confirm');
  assert.equal(s('done', 'done'), 'done');
  assert.equal(s('done', 'todo'), 'partial');
  assert.equal(s(), 'todo');
});

test('next steps are limited to this screen', () => {
  const r = arrange(layout, [node('a'), node('d')]);
  assert.deepEqual(nextHere([{check: 'a'}, {check: 'd'}], r), {mine: [{check: 'a'}], elsewhere: false});
  assert.deepEqual(nextHere([{check: 'd'}], r), {mine: [], elsewhere: true});
  assert.deepEqual(nextHere(undefined, r), {mine: [], elsewhere: false});
});

test('editing keeps every step exactly once', () => {
  const all = l => [...l.groups.flatMap(g => g.steps), ...l.hidden].sort().join('');
  let l = moveStep(layout, 'c', 'g1', 1);
  assert.deepEqual(l.groups[0].steps, ['b', 'c', 'a']);
  l = moveStep(l, 'd', 'g2');
  l = moveStep(l, 'a', null);
  assert.deepEqual([l.groups[1].steps, l.hidden], [['d'], ['a']]);
  l = removeGroup(l, 'g1');
  assert.equal(all(l), 'abcd');
  assert.deepEqual(layout.groups[0].steps, ['b', 'a']);
});

test('groups can be added, renamed and reordered', () => {
  const l = renameGroup(addGroup(layout), 'g3', '丙');
  assert.deepEqual(moveGroup(l, 'g3', -1).groups.map(g => g.title), ['甲', '丙', '乙']);
  assert.equal(moveGroup(l, 'g1', -1), l);
  assert.equal(new Set(addGroup(removeGroup(l, 'g1')).groups.map(g => g.id)).size, 3);
});

test('an empty screen or an unnamed group cannot be saved', () => {
  assert.deepEqual(layoutErrors(layout), []);
  assert.equal(layoutErrors({groups: [{id: 'g1', title: ' ', steps: []}], hidden: []}).length, 2);
});
