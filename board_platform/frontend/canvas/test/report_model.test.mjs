import test from 'node:test';
import assert from 'node:assert/strict';
import {bucketLabel, durationHistogram, looseIssues, outOfPlace, pathGroups, quantile, rateRuns, robustRange, spread, spreadLimit,
  stepReasons, ticksTo, timeTicks, trimTrend} from '../src/board/report_model.js';

test('count axes never repeat a label', () => {
  for (const max of [0, 1, 2, 3, 5, 7, 12, 99, 192, 301]) {
    const ticks = ticksTo(max, 3, true);
    assert.equal(new Set(ticks).size, ticks.length);
    assert.ok(ticks.every(Number.isInteger));
    assert.ok(ticks.at(-1) >= max && ticks.length <= 4, `${max}: ${ticks}`);
  }
  assert.deepEqual(ticksTo(1, 3, true), [0, 1]);
});

test('quantiles match the server (linear interpolation)', () => {
  assert.equal(quantile([], 0.5), null);
  assert.equal(quantile([1, 2, 3, 4], 0.5), 2.5);
  assert.deepEqual(spread([3, 1]), {n: 2, min: 1, median: 2, p90: 2.8, max: 3});
  assert.deepEqual(spread([]), {n: 0, min: null, median: null, p90: null, max: null});
});

test('time ticks contain the range', () => {
  const ticks = timeTicks(276, 381);
  assert.ok(ticks[0] <= 276 && ticks.at(-1) >= 381 && ticks.length <= 8);
  assert.deepEqual(timeTicks(60, 60), [60, 61]);
});

const usual = Array.from({length: 40}, (_, i) => 300 + i);

test('a stray value does not stretch the range, but few values are all kept', () => {
  assert.deepEqual(robustRange([36.8, ...usual, 4000]), [300, 339]);
  assert.deepEqual(robustRange([5, 300]), [5, 300]);
  assert.deepEqual(robustRange([]), [0, 1]);
  assert.deepEqual(robustRange(Array(20).fill(60)), [60, 60]);
});

test('the histogram splits qualified cycles from the rest and loses none', () => {
  const points = [...usual.map((durationS, i) => ({durationS, effective: i % 4 ? 'ok' : 'ng'})),
    {durationS: 310, effective: 'review'}, {durationS: 36.8, effective: 'ng'}, {durationS: 4000, effective: 'ok'}];
  const h = durationHistogram(points);
  const total = g => g.bins.reduce((n, b) => n + b.n, 0) + g.short.length + g.long.length;
  assert.equal(total(h.ok), 31);
  assert.equal(total(h.other), 12);
  assert.deepEqual(h.other.short, [36.8]);
  assert.deepEqual(h.ok.long, [4000]);
  assert.equal(h.ok.bins.length, h.other.bins.length);
  assert.equal(durationHistogram([{durationS: 50, effective: 'ok'}]).ok.bins[0].n, 1);
});

test('step axis: one extreme maximum is cut, a standard always fits', () => {
  const rows = [{p10: 10, p90: 20, max: 310, standardS: null}, {p10: 28, p90: 43, max: 62, standardS: null}];
  assert.equal(spreadLimit(rows), 62);
  assert.equal(spreadLimit([...rows, {p10: 1, p90: 2, max: 3, standardS: 90}]), 90);
});

test('the trend starts where the records do', () => {
  const at = (cycles, i) => ({bucket: `d${i}`, cycles});
  const late = trimTrend([...Array(20).fill(0), 3, 0, 2].map(at));
  assert.equal(late.rows.length, 7);
  assert.match(late.note, /更早的时段没有/);
  assert.deepEqual(trimTrend([1, 0, 2].map(at)), {rows: [1, 0, 2].map(at), note: null});
  const long = trimTrend(Array(200).fill(1).map(at));
  assert.equal(long.rows.length, 120);
  assert.match(long.note, /120/);
  assert.deepEqual(trimTrend([]), {rows: [], note: null});
  const old = trimTrend([...Array(5).fill(1), ...Array(200).fill(0)].map(at));
  assert.equal(old.rows.length, 5);
});

test('empty buckets break the rate line', () => {
  const at = compliance => ({compliance});
  assert.deepEqual(rateRuns([at(null), at(0.5), at(0), at(null), at(undefined), at(1)]), [[1, 2], [5]]);
});

test('bucket labels', () => {
  const day = [{bucket: '2026-12-24 09:00'}, {bucket: '2026-12-24 10:00'}];
  assert.equal(bucketLabel('2026-12-24 09:00', day), '9时');
  assert.equal(bucketLabel('2026-12-24 09:00', [...day, {bucket: '2026-12-25 00:00'}]), '12-24 9时');
  assert.equal(bucketLabel('2026-12-24', []), '12-24');
  assert.equal(bucketLabel('2026-12-24 早班', [{bucket: '2026-12-24 早班'}, {bucket: '2026-12-25 早班'}]), '12-24 早班');
});

const step = (check, outcome, extra = {}) => ({check, target: null, outcome, status: 'missing', ...extra});
const issue = (type, label, message, target_id = null) => ({type, label, message, target_id});

test('only the steps that moved are marked, not all they overtook', () => {
  assert.deepEqual(outOfPlace([]), []);
  assert.deepEqual(outOfPlace([0, 1, 2]), []);
  assert.deepEqual(outOfPlace([0, 1, 10, 5, 6, 9, 7, 8, 11]), [2, 5]);
  assert.equal(outOfPlace([2, 1, 0]).length, 2);
});

test('finished steps fold into runs, others stay on their own', () => {
  const groups = pathGroups([step('a', 'done'), step('b', 'done'), step('c', 'failed'), step('d', 'done'), step('e', 'uncertain')]);
  assert.deepEqual(groups.map(g => g.done?.map(s => s.check).join('') || g.step.check), ['ab', 'c', 'd', 'e']);
});

test('reasons: own reason, then issues (repeats counted), then the status', () => {
  const cycle = {issues: [issue('wrong_order', 'm', 'x', 'A'), issue('wrong_order', 'm', 'x', 'B'), issue('missing_step', 'u', 'gone')]};
  assert.deepEqual(stepReasons(cycle, step('m', 'failed')), [{text: 'x', times: 2}]);
  assert.deepEqual(stepReasons(cycle, step('m', 'failed', {target: 'A', reason: 'r'})), [{text: 'r', times: 1}, {text: 'x', times: 1}]);
  assert.deepEqual(stepReasons(cycle, step('m', 'failed', {reason: 'x'})), [{text: 'x', times: 2}]);
  assert.match(stepReasons(cycle, step('u', 'uncertain'))[0].text, /人工确认/);
  assert.match(stepReasons(cycle, step('z', 'failed', {status: 'partial'}))[0].text, /一部分/);
  assert.deepEqual(stepReasons(cycle, step('m', 'done')), []);
});

test('issues of finished steps are still listed', () => {
  const cycle = {steps: [step('a', 'done'), step('m', 'failed')],
    issues: [issue('wrong_order', 'a', 'late'), issue('wrong_order', 'a', 'late'), issue('wrong_order', 'm', 'x')]};
  assert.deepEqual(looseIssues(cycle), [{type: 'wrong_order', message: 'late', times: 2}]);
});
