import test from 'node:test';
import assert from 'node:assert/strict';
import {createEditor, dragEdge, fillGaps, finishDrag, isDirty, laneOf, laneScore, moveEdge, normalize, payload, problem,
  redo, removeRow, setFields, setLabel, startHere, truthKey, undo} from '../truth_model.mjs';

const W = {start_s: 100, end_s: 200};
const row = (check, start_s, end_s, extra = {}) => ({check, target: null, start_s, end_s, occluded: false, note: '', ...extra});
const shape = s => s.rows.map(r => [r.check, r.start_s, r.end_s]);

test('normalize keeps the track contiguous and joins idle, never repeated steps', () => {
  const rows = normalize([row('dip', 100, 110), row('dip', 110, 120), row('idle', 120, 130), row('idle', 130, 150),
    row('x', 150, 150.001), row('mark', 151, 190)], W);
  assert.deepEqual(rows.map(r => [r.check, r.start_s, r.end_s]),
    [['dip', 100, 110], ['dip', 110, 120], ['idle', 120, 150], ['mark', 150, 200]]);
});

test('a step starts at the playhead: the row under it is split there', () => {
  let s = createEditor([row('idle', 100, 200)], W);
  s = startHere(s, {check: 'dip'}, 130.333, W);
  assert.deepEqual(shape(s), [['idle', 100, 130.33], ['dip', 130.33, 200]]);
  assert.equal(s.rows.find(r => r.uid === s.selected).check, 'dip');
  s = startHere(s, {check: 'mark', target: 'A'}, 150, W);
  assert.deepEqual(shape(s), [['idle', 100, 130.33], ['dip', 130.33, 150], ['mark', 150, 200]]);
  assert.equal(s.rows[2].target, 'A');
  s = startHere(s, {check: 'idle'}, 150.02, W);
  assert.deepEqual(shape(s).at(-1), ['idle', 150, 200], 'at the very start of a row it is relabelled');
});

test('edges move the shared completion and stay inside both rows', () => {
  let s = createEditor([row('dip', 100, 120), row('mark', 120, 150), row('idle', 150, 200)], W);
  const mark = s.rows[1].uid;
  s = moveEdge(s, mark, 'start', 110);
  assert.deepEqual(shape(s).slice(0, 2), [['dip', 100, 110], ['mark', 110, 150]], 'start = the previous completion');
  s = moveEdge(s, mark, 'end', 500);
  assert.deepEqual(shape(s).slice(1), [['mark', 110, 199.95], ['idle', 199.95, 200]]);
  assert.equal(moveEdge(s, s.rows[0].uid, 'start', 105), s, 'the window start does not move');
});

test('remove gives the time to the row before; relabel can join idle rows', () => {
  let s = createEditor([row('idle', 100, 120), row('dip', 120, 150), row('idle', 150, 200)], W);
  s = setLabel(s, s.rows[1].uid, {check: 'idle'}, W);
  assert.deepEqual(shape(s), [['idle', 100, 200]]);
  s = undo(s);
  s = removeRow(s, s.rows[1].uid, W);
  assert.deepEqual(shape(s), [['idle', 100, 200]]);
  s = createEditor([row('dip', 100, 120), row('mark', 120, 200)], W);
  s = removeRow(s, s.rows[0].uid, W);
  assert.deepEqual(shape(s), [['mark', 100, 200]], 'the first row gives its time to the next');
  assert.equal(removeRow(s, s.rows[0].uid, W), s, 'the last row stays');
});

test('undo and redo walk the history; a drag is one step', () => {
  let s = createEditor([row('dip', 100, 120), row('idle', 120, 200)], W);
  const uid = s.rows[0].uid, before = s.rows;
  s = dragEdge(s, uid, 'end', 130);
  s = dragEdge(s, uid, 'end', 140);
  s = finishDrag(s, before);
  assert.equal(s.rows[0].end_s, 140);
  s = undo(s);
  assert.equal(s.rows[0].end_s, 120, 'the whole drag is undone at once');
  s = redo(s);
  assert.equal(s.rows[0].end_s, 140);
  s = setFields(s, uid, {occluded: true, note: '被头挡住'});
  assert.equal(s.rows[0].occluded, true);
  assert.equal(undo(s).rows[0].occluded, false);
  assert.equal(finishDrag(s, s.rows), s, 'a click without moving adds no history');
});

test('unreviewed stretches are filled from the draft', () => {
  const draft = [row('idle', 100, 140), row('dip', 140, 200)];
  const rows = fillGaps([row('mark', 120, 160)], draft, W);
  assert.deepEqual(rows.map(r => [r.check, r.start_s, r.end_s]), [['idle', 100, 120], ['mark', 120, 160], ['dip', 160, 200]]);
  assert.equal(problem(rows, W), null);
});

test('problems a save would refuse', () => {
  assert.equal(problem([], W), '时间线是空的');
  assert.match(problem([row('dip', 101, 200)], W), /第一段/);
  assert.match(problem([row('dip', 100, 150), row('idle', 151, 200)], W), /第 2 段前有空档/);
  assert.match(problem([row('dip', 100, 150)], W), /最后一段/);
});

test('dirty compares content, not ids; payload drops ids', () => {
  const saved = [row('dip', 100, 200)];
  const s = createEditor(saved, W);
  assert.equal(isDirty(s, saved), false);
  assert.equal(isDirty(setFields(s, s.rows[0].uid, {note: 'x'}), saved), true);
  assert.deepEqual(payload(s), saved);
});

test('lanes and keys', () => {
  const nodes = [{check: 'dip', target: null}, {check: 'mark', target: null}, {check: 'mark', target: 'B'}];
  assert.equal(laneOf(nodes, {check: 'mark', target: 'B'}), 2);
  assert.equal(laneOf(nodes, {check: 'mark', target: 'A'}), 1);
  assert.equal(laneOf(nodes, {check: 'idle'}), 'idle');
  assert.equal(laneOf(nodes, {check: 'x'}), -1);
  const k = (key, extra = {}) => truthKey({key, target: {tagName: 'BODY'}, ...extra});
  assert.deepEqual(['i', 'N', 'x', 'Delete', 'Escape'].map(x => k(x)), ['start', 'idle', 'off_sop', 'delete', 'escape']);
  assert.equal(k('z', {ctrlKey: true}), 'undo');
  assert.equal(k('Z', {ctrlKey: true, shiftKey: true}), 'redo');
  assert.equal(k('i', {target: {tagName: 'INPUT'}}), null);
  assert.equal(k(' '), null, 'playback keys are left to the player');
  const compare = {perCheck: {dip: {matched: 2, truth: 3, missed: [{}], missedOccluded: [], extra: [{}, {}], medianError_s: 0.4}}};
  assert.deepEqual(laneScore(compare, {check: 'dip'}), {matched: 2, truth: 3, missed: 1, occluded: 0, extra: 2, median: 0.4});
  assert.equal(laneScore(null, {check: 'dip'}), null);
});
