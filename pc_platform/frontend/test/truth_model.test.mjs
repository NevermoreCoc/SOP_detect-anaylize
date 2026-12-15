import test from 'node:test';
import assert from 'node:assert/strict';
import {begin, cancel, createEditor, dragEdge, finish, finishDrag, followView, isDirty, laneOf, laneScore, missingNodes, moveEdge,
  nextNode, normalize, orderIssues, panView, payload, problem, redo, removeRow, replaceAll, restorable, setFields, setLabel, truthKey,
  undo, viewOf, zoomView} from '../models/truth_model.mjs';

const W = {start_s: 100, end_s: 200};
const row = (check, start_s, end_s, extra = {}) => ({check, target: null, start_s, end_s, occluded: false, note: '', ...extra});
const shape = s => s.rows.map(r => [r.check, r.start_s, r.end_s]);
const NODES = [{check: 'wipe'}, {check: 'seal'}, {check: 'dip'}];

test('normalize keeps gaps, clips to the window and lets no row overlap the one before', () => {
  const rows = normalize([row('mark', 150, 170), row('dip', 90, 110), row('seal', 165, 180), row('x', 120, 120.001),
    row('wipe', 175, 179.99), row('dip', 190, 230)], W);
  assert.deepEqual(rows.map(r => [r.check, r.start_s, r.end_s]),
    [['dip', 100, 110], ['mark', 150, 170], ['seal', 170, 180], ['dip', 190, 200]]);
});

test('Enter twice marks the next step from start to completion; the rest stays unmarked', () => {
  let s = createEditor([], W);
  assert.equal(nextNode(s.rows, NODES, 120), 0);
  s = begin(s, NODES[0], 120);
  assert.deepEqual(s.pending, {check: 'wipe', target: null, start_s: 120});
  assert.equal(s.rows.length, 0, 'nothing is marked until it is completed');
  s = finish(s, 130.333, W);
  assert.deepEqual(shape(s), [['wipe', 120, 130.33]]);
  assert.equal(s.pending, null);
  assert.equal(nextNode(s.rows, NODES, 140), 1);
  assert.equal(nextNode(s.rows, NODES, 110), 0, 'before the first start the first step is still next');
  s = finish(begin(s, NODES[1], 150), 160, W);
  s = finish(begin(s, NODES[2], 170), 165, W);
  assert.deepEqual(shape(s), [['wipe', 120, 130.33], ['seal', 150, 160], ['dip', 165, 170]], 'pressed backwards it still works');
  assert.equal(nextNode(s.rows, NODES, 190), null, 'after the last step nothing is next');
  assert.equal(finish(begin(s, NODES[0], 180), 180.01, W).rows, s.rows, 'too short changes nothing');
  assert.equal(cancel(begin(s, NODES[0], 180)).pending, null);
  assert.equal(finish(s, 190, W), s, 'without a pending step nothing happens');
  assert.deepEqual(shape(undo(s)), [['wipe', 120, 130.33], ['seal', 150, 160]], 'each completed step is one undo');
});

test('a newly marked step wins over the rows it covers or overlaps', () => {
  let s = createEditor([row('wipe', 110, 130), row('seal', 135, 140), row('dip', 145, 170)], W);
  s = finish(begin(s, {check: 'mark', target: 'A'}, 125), 150, W);
  assert.deepEqual(shape(s), [['wipe', 110, 125], ['mark', 125, 150], ['dip', 150, 170]]);
  assert.equal(s.rows[1].target, 'A');
  s = finish(begin(s, {check: 'x'}, 99), 101, W);
  assert.deepEqual(shape(s)[0], ['x', 100, 101], 'clipped to the window');
});

test('edges move inside the gap around the row and keep it at least 0.05 s long', () => {
  let s = createEditor([row('wipe', 110, 120), row('seal', 130, 150), row('dip', 160, 170)], W);
  const uid = s.rows[1].uid;
  s = moveEdge(s, uid, 'start', 125, W);
  s = moveEdge(s, uid, 'end', 155, W);
  assert.deepEqual(shape(s)[1], ['seal', 125, 155]);
  s = moveEdge(s, uid, 'start', 100, W);
  s = moveEdge(s, uid, 'end', 199, W);
  assert.deepEqual(shape(s)[1], ['seal', 120, 160], 'stopped by the neighbours');
  s = moveEdge(s, uid, 'end', 50, W);
  assert.deepEqual(shape(s)[1], ['seal', 120, 120.05]);
  assert.equal(moveEdge(s, uid, 'end', 120.05, W), s, 'no move, no history');
  const first = createEditor([row('wipe', 110, 120)], W);
  assert.deepEqual(shape(moveEdge(first, first.rows[0].uid, 'start', 90, W)), [['wipe', 100, 120]], 'stopped by the window');
});

test('relabel, fields, remove (time becomes unmarked), replace all, undo and redo', () => {
  let s = createEditor([row('wipe', 110, 120), row('seal', 130, 150)], W);
  const uid = s.rows[0].uid;
  s = setLabel(s, uid, {check: 'dip', target: 'A'});
  s = setFields(s, uid, {occluded: true, note: '挡住'});
  assert.deepEqual(s.rows[0], {...row('dip', 110, 120, {target: 'A', occluded: true, note: '挡住'}), uid});
  s = removeRow({...s, selected: uid}, uid);
  assert.deepEqual(shape(s), [['seal', 130, 150]]);
  assert.equal(s.selected, null);
  s = replaceAll(s, [], W);
  assert.deepEqual(shape(s), []);
  s = undo(undo(s));
  assert.deepEqual(shape(s), [['dip', 110, 120], ['seal', 130, 150]]);
  s = redo(s);
  assert.deepEqual(shape(s), [['seal', 130, 150]]);
});

test('a drag is one undo step', () => {
  let s = createEditor([row('wipe', 110, 120)], W);
  const before = s.rows, uid = s.rows[0].uid;
  s = dragEdge(s, uid, 'end', 125, W);
  s = dragEdge(s, uid, 'end', 128, W);
  assert.equal(s.undo.length, 0);
  s = finishDrag(s, before);
  assert.deepEqual(shape(s), [['wipe', 110, 128]]);
  assert.deepEqual(shape(undo(s)), [['wipe', 110, 120]]);
  assert.equal(finishDrag(s, s.rows), s);
});

test('problems a save would refuse', () => {
  assert.equal(problem([], W), '还没有标任何工步');
  assert.equal(problem([row('dip', 110, 120), row('dip', 150, 160)], W), null, 'gaps are fine');
  assert.equal(problem([row('dip', 110, 120), row('dip', 115, 160)], W), '第 2 段与上一段重叠');
  assert.equal(problem([row('dip', 90, 120)], W), '第 1 段超出本轮时间段');
});

test('dirty compares content, not ids; payload drops ids', () => {
  const saved = [row('dip', 110, 120)];
  const s = createEditor(saved, W);
  assert.equal(isDirty(s, saved), false);
  assert.equal(isDirty(setFields(s, s.rows[0].uid, {note: 'x'}), saved), true);
  assert.equal(isDirty(createEditor([], W), []), false);
  assert.deepEqual(payload(s), saved);
});

test('nodes and keys', () => {
  const nodes = [{check: 'dip', target: null}, {check: 'mark', target: null}, {check: 'mark', target: 'B'}];
  assert.equal(laneOf(nodes, {check: 'mark', target: 'B'}), 2);
  assert.equal(laneOf(nodes, {check: 'mark', target: 'A'}), 1);
  assert.equal(laneOf(nodes, {check: 'x'}), -1);
  const k = (key, extra = {}) => truthKey({key, target: {tagName: 'BODY'}, ...extra});
  assert.deepEqual(['Enter', 'Escape', 's', 'E', 'r', 'Delete', ',', '.'].map(x => k(x)),
    ['mark', 'escape', 'start-here', 'end-here', 'loop', 'delete', 'nudge-back', 'nudge-on']);
  assert.equal(k('<', {shiftKey: true}), 'nudge-back-1');
  assert.equal(k('>', {shiftKey: true}), 'nudge-on-1');
  assert.equal(truthKey({key: 'Enter', target: {tagName: 'BUTTON'}}), null, 'Enter on a button stays a click');
  assert.equal(k('z', {ctrlKey: true}), 'undo');
  assert.equal(k('Z', {ctrlKey: true, shiftKey: true}), 'redo');
  assert.equal(k('e', {target: {tagName: 'INPUT'}}), null);
  assert.deepEqual([' ', 'i', 'n', 'x', 'c'].map(x => k(x)), [null, null, null, null, null], 'playback keys are left to the player');
  const compare = {perCheck: {dip: {matched: 2, truth: 3, missed: [{}], missedOccluded: [], extra: [{}, {}], medianError_s: 0.4}}};
  assert.deepEqual(laneScore(compare, {check: 'dip'}), {matched: 2, truth: 3, missed: 1, occluded: 0, extra: 2, median: 0.4});
  assert.equal(laneScore(null, {check: 'dip'}), null);
});

test('hints: steps never marked, and steps done before their prerequisites', () => {
  const rows = createEditor([row('seal', 100, 120, {target: 'A'}), row('wipe', 120, 140, {target: 'B'}),
    row('seal', 150, 160, {target: 'B'})], W).rows;
  assert.deepEqual(missingNodes(rows, NODES), [2]);
  const recipe = {cards: [{checks: [{id: 'wipe'}, {id: 'seal', requires: [{from: ['wipe'], scope: 'same_target'}]}, {id: 'dip',
    requires: [{from: ['wipe', 'seal'], scope: 'all'}]}]}]};
  assert.deepEqual(orderIssues(rows, recipe).map(x => [x.index, x.check, x.missing]), [[0, 'seal', ['wipe']]]);
  const all = createEditor([row('dip', 100, 110), row('wipe', 110, 200)], W).rows;
  assert.deepEqual(orderIssues(all, recipe).map(x => x.missing), [['wipe', 'seal']]);
});

test('zoom keeps the anchor in place, stays inside the window and follows the playhead', () => {
  const v = zoomView(null, W, 4, 150);
  assert.deepEqual(v, {start_s: 137.5, end_s: 162.5});
  assert.equal(zoomView(v, W, 1 / 8, 150), null, 'zooming out past the window is the whole window');
  assert.equal(zoomView(null, W, 1000, 150).end_s - zoomView(null, W, 1000, 150).start_s, 4, 'at most 4 s on screen');
  assert.deepEqual(panView(v, W, 100), {start_s: 175, end_s: 200});
  assert.equal(panView(null, W, 5), null);
  assert.equal(followView(v, W, 150), v);
  assert.deepEqual(followView(v, W, 162), {start_s: 159.5, end_s: 184.5});
  const end = {start_s: 175, end_s: 200};
  assert.equal(followView(end, W, 199), end, 'at the window end it cannot move: the same view, so no endless redraw');
  assert.equal(followView(end, W, 230), end, 'past the end as well');
  assert.deepEqual(viewOf(null, W), {start_s: 100, end_s: 200});
});

test('an unsaved copy is offered only on the version it was based on', () => {
  const rows = [row('dip', 100, 200)];
  assert.equal(restorable({basedOn: null, rows}, []).rows, rows);
  assert.equal(restorable({basedOn: 1, rows}, [1, 2]), null);
  assert.equal(restorable({basedOn: 2, rows}, [1, 2]).rows, rows);
  assert.equal(restorable({basedOn: null, rows: []}, []), null);
  assert.equal(restorable(null, []), null);
});
