import test from 'node:test';
import assert from 'node:assert/strict';
import {completeHere, createEditor, dragEdge, fillGaps, finishDrag, followView, isDirty, laneOf, laneScore, missingNodes, moveEdge,
  nextNode, normalize, orderIssues, panView, payload, problem, progress, redo, removeRow, replaceAll, restorable, rowAfter, setFields,
  setLabel, startHere, truthKey, undo, viewOf, zoomView} from '../truth_model.mjs';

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

const NODES = [{check: 'wipe'}, {check: 'seal'}, {check: 'dip'}];

test('Enter marks the next step done at the playhead, in recipe order, starting from a blank track', () => {
  let s = createEditor([row('idle', 100, 200)], W);
  assert.equal(nextNode(s.rows, NODES, 120), 0);
  s = completeHere(s, NODES[nextNode(s.rows, NODES, 120)], 120, W);
  assert.deepEqual(shape(s), [['wipe', 100, 120], ['idle', 120, 200]]);
  assert.equal(s.rows[0].checked, true, 'seen while watching');
  assert.equal(s.selected, null);
  assert.equal(nextNode(s.rows, NODES, 150), 1);
  assert.equal(nextNode(s.rows, NODES, 110), 0, 'before the first completion the first step is still next');
  s = completeHere(s, NODES[1], 150, W);
  s = completeHere(s, NODES[2], 180, W);
  assert.deepEqual(shape(s), [['wipe', 100, 120], ['seal', 120, 150], ['dip', 150, 180], ['idle', 180, 200]]);
  assert.equal(nextNode(s.rows, NODES, 190), null, 'after the last step nothing is next');
  assert.equal(completeHere(s, NODES[0], 150.01, W), s, 'on a row start nothing changes');
  s = undo(s);
  assert.deepEqual(shape(s).at(-1), ['idle', 150, 200]);
});

test('marking inside a step row keeps that step done at its own end', () => {
  let s = createEditor([row('idle', 100, 120), row('dip', 120, 200)], W);
  s = completeHere(s, {check: 'seal', target: 'A'}, 160, W);
  assert.deepEqual(shape(s), [['idle', 100, 120], ['seal', 120, 160], ['dip', 160, 200]]);
  assert.equal(s.rows[1].target, 'A');
});

test('another draft replaces the track in one undoable step; checked rows are saved and count as edits', () => {
  let s = createEditor([row('idle', 100, 200)], W);
  s = replaceAll(s, [row('dip', 100, 150), row('idle', 150, 200)], W);
  assert.deepEqual(shape(s), [['dip', 100, 150], ['idle', 150, 200]]);
  assert.deepEqual(shape(undo(s)), [['idle', 100, 200]]);
  const saved = payload(s);
  s = setFields(s, s.rows[0].uid, {checked: true});
  assert.ok(isDirty(s, saved));
  assert.deepEqual(payload(s).map(r => r.checked), [true, undefined]);
  assert.deepEqual(progress(s.rows), {checked: 1, total: 2});
  assert.equal(rowAfter(s.rows, s.rows[0].uid), s.rows[1]);
  assert.equal(rowAfter(s.rows, s.rows[1].uid), null);
});

test('hints: steps never marked, and steps done before their prerequisites', () => {
  const rows = createEditor([row('seal', 100, 120, {target: 'A'}), row('wipe', 120, 140, {target: 'B'}),
    row('seal', 140, 160, {target: 'B'}), row('idle', 160, 200)], W).rows;
  assert.deepEqual(missingNodes(rows, NODES), [2]);
  const recipe = {cards: [{checks: [{id: 'wipe'}, {id: 'seal', requires: [{from: ['wipe'], scope: 'same_target'}]}, {id: 'dip',
    requires: [{from: ['wipe', 'seal'], scope: 'all'}]}]}]};
  assert.deepEqual(orderIssues(rows, recipe).map(x => [x.index, x.check, x.missing]), [[0, 'seal', ['wipe']]]);
  const all = createEditor([row('dip', 100, 110), row('wipe', 110, 200)], W).rows;
  assert.deepEqual(orderIssues(all, recipe).map(x => x.missing), [['wipe', 'seal']]);
});

test('new keys: Enter, E, C, R and nudges; Enter on a button stays a click', () => {
  const k = (key, extra = {}) => truthKey({key, target: {tagName: 'BODY'}, ...extra});
  assert.equal(k('Enter'), 'complete-next');
  assert.equal(truthKey({key: 'Enter', target: {tagName: 'BUTTON'}}), null);
  assert.equal(k('e'), 'end-here');
  assert.equal(k('c'), 'check-next');
  assert.equal(k('r'), 'loop');
  assert.equal(k(','), 'nudge-back');
  assert.equal(k('<', {shiftKey: true}), 'nudge-back-1');
  assert.equal(k('>', {shiftKey: true}), 'nudge-on-1');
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
