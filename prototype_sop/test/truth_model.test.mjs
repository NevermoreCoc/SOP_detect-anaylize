import test from 'node:test';
import assert from 'node:assert/strict';
import {addRow, createEditor, dragEdge, finishDrag, isDirty, laneOf, laneScore, markIn, markOut, payload, redo, removeRow,
  setEdge, truthKey, undo, updateRow} from '../truth_model.mjs';

const W = {start_s: 100, end_s: 200};
const lane = {check: 'dip', target: null};

test('I then O on a lane adds a row, in either order', () => {
  let s = createEditor();
  s = markIn(s, lane, 120.333, W);
  assert.deepEqual(s.pending, {check: 'dip', target: null, t: 120.33});
  assert.equal(s.rows.length, 0, 'a pending start is not a row yet');
  s = markOut(s, lane, 118, W);
  assert.deepEqual(payload(s), [{check: 'dip', target: null, occluded: false, note: '', start_s: 118, end_s: 120.33}]);
  assert.equal(s.selected, s.rows[0].uid);
  assert.equal(s.pending, null);
});

test('O without a start, or on another lane, does nothing', () => {
  const s = createEditor();
  assert.equal(markOut(s, lane, 120, W), s);
  const started = markIn(s, lane, 120, W);
  assert.equal(markOut(started, {check: 'mark', target: 'A'}, 125, W), started);
});

test('I and O move the edges of the selected row and keep it valid', () => {
  let s = addRow(createEditor(), {check: 'dip', start_s: 110, end_s: 120}, W);
  s = markIn(s, lane, 125, W);
  assert.equal(s.rows[0].start_s, 119.9, 'start never passes the end');
  s = markOut(s, lane, 250, W);
  assert.equal(s.rows[0].end_s, 200, 'clamped to the window');
  assert.deepEqual(setEdge({start_s: 110, end_s: 120}, 'end', 105, W), {start_s: 110, end_s: 110.1});
});

test('undo and redo walk the history; a drag is one step', () => {
  let s = addRow(createEditor(), {check: 'dip', start_s: 110, end_s: 120}, W);
  const uid = s.rows[0].uid;
  const before = s.rows;
  s = dragEdge(s, uid, 'end', 130, W);
  s = dragEdge(s, uid, 'end', 140, W);
  s = finishDrag(s, before);
  assert.equal(s.rows[0].end_s, 140);
  s = undo(s);
  assert.equal(s.rows[0].end_s, 120, 'the whole drag is undone at once');
  s = redo(s);
  assert.equal(s.rows[0].end_s, 140);
  s = removeRow(s, uid);
  assert.equal(s.rows.length, 0);
  assert.equal(s.selected, null);
  s = undo(s);
  assert.equal(s.rows[0].end_s, 140, 'the removal is undone first');
  s = undo(undo(s));
  assert.equal(s.rows.length, 0, 'then the drag, then the added row');
  assert.equal(undo(createEditor()).rows.length, 0);
  assert.equal(finishDrag(s, s.rows), s, 'a click without moving adds no history');
});

test('dirty compares content, not order or ids', () => {
  const saved = [{check: 'dip', target: null, start_s: 110, end_s: 120, occluded: false, note: ''}];
  let s = createEditor(saved);
  assert.equal(isDirty(s, saved), false);
  s = updateRow(s, s.rows[0].uid, {occluded: true}, W);
  assert.equal(isDirty(s, saved), true);
  assert.equal(isDirty(createEditor(), []), false);
});

test('rows go to the lane of their check and target', () => {
  const nodes = [{check: 'dip', target: null}, {check: 'mark', target: null}, {check: 'mark', target: 'B'}];
  assert.equal(laneOf(nodes, {check: 'mark', target: 'B'}), 2);
  assert.equal(laneOf(nodes, {check: 'mark', target: 'A'}), 1);
  assert.equal(laneOf(nodes, {check: 'x', target: null}), -1);
});

test('keys', () => {
  const k = (key, extra = {}) => truthKey({key, target: {tagName: 'BODY'}, ...extra});
  assert.equal(k('i'), 'in');
  assert.equal(k('O'), 'out');
  assert.equal(k('Delete'), 'delete');
  assert.equal(k('z', {ctrlKey: true}), 'undo');
  assert.equal(k('Z', {ctrlKey: true, shiftKey: true}), 'redo');
  assert.equal(k('y', {ctrlKey: true}), 'redo');
  assert.equal(k('i', {target: {tagName: 'INPUT'}}), null);
  assert.equal(k(' '), null, 'playback keys are left to the player');
});

test('lane score from the comparison', () => {
  const compare = {perCheck: {dip: {matched: 2, truth: 3, missed: [{}], missedOccluded: [], extra: [{}, {}]}}};
  assert.deepEqual(laneScore(compare, {check: 'dip'}), {matched: 2, truth: 3, missed: 1, occluded: 0, extra: 2});
  assert.equal(laneScore(compare, {check: 'mark'}), null);
  assert.equal(laneScore(null, {check: 'dip'}), null);
});
