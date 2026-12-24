import test from 'node:test';
import assert from 'node:assert/strict';
import {alignTrend, bucketLabel, cardColumns, cardView, countTop, forgetIssues, labelEvery, reminderOf, remindersBetween, secondsTop, segments,
  untold, windowTrend} from '../src/board/overview_model.js';

const T = 1_000_000, EVERY = 4000;
const day = (n, cycles = 0) => ({bucket: `2026-12-${String(n).padStart(2, '0')}`, cycles, ok: cycles, ng: 0, pending: 0,
  compliance: cycles ? 1 : null});
const view = (live, extra = {}) => cardView({station: {}, live, polledAt: T, error: null, now: T, every: EVERY, ...extra});
const running = (snapshot, extra = {}) => ({state: 'running', cycle: {state: 'running', start: 5, snapshot}, ...extra});
const node = (check, field) => ({check, target: null, name: `${check} 名`, field});

test('the trend drops its empty lead-in but keeps a week, and says so', () => {
  const month = Array.from({length: 30}, (_, i) => day(i + 1, i === 28 ? 5 : 0));
  const {rows, note} = windowTrend(month);
  assert.equal(rows.length, 7);
  assert.equal(rows[0].bucket, '2026-12-24');
  assert.equal(note, '12/24 之前没有轮');
  assert.deepEqual(windowTrend([day(1, 2), day(2)]), {rows: [day(1, 2), day(2)], note: null});
  assert.deepEqual(windowTrend([day(1), day(2)]), {rows: [], note: null});
});

test('a long range is cut to its latest part', () => {
  const {rows, note} = windowTrend(Array.from({length: 90}, () => day(1, 1)));
  assert.equal(rows.length, 45);
  assert.equal(note, '只画最近 45 天');
  assert.equal(windowTrend(Array.from({length: 30}, () => day(1, 1)), 'hour').note, '只画最近 24 小时');
});

test('station trends follow the buckets of the main chart', () => {
  const out = alignTrend([day(1), day(2)], [day(2, 3), day(9, 1)]);
  assert.deepEqual(out.map(r => [r.bucket, r.cycles, r.compliance]), [['2026-12-01', 0, null], ['2026-12-02', 3, 1]]);
});

test('missing values break the line instead of joining over them', () => {
  assert.deepEqual(segments([null, 0, 1, null, undefined, 0.5]), [[[1, 0], [2, 1]], [[5, 0.5]]]);
  assert.deepEqual(segments([]), []);
});

test('axis tops are round and labels never crowd', () => {
  assert.deepEqual([0, 1, 3, 9, 11, 45, 248].map(countTop), [2, 2, 4, 10, 20, 50, 300]);
  assert.deepEqual([12, 61, 381, 700].map(secondsTop), [20, 120, 480, 1200]);
  assert.equal(labelEvery(30, 600), 3);
  assert.equal(labelEvery(0, 0), 1);
  assert.deepEqual(['2026-12-03', '2026-12-03 09:00', '早班'].map(bucketLabel), ['12/3', '9 时', '早班']);
});

test('station cards and the add tile always fill their rows', () => {
  const plan = (n, w) => { const {cols, span} = cardColumns(n, w); return [cols, span]; };
  assert.deepEqual([4, 5, 6, 8, 9, 12].map(n => plan(n, 1872)), [[4, 4], [5, 5], [4, 2], [5, 2], [5, 1], [5, 3]]);
  assert.deepEqual([4, 8].map(n => plan(n, 1318)), [[3, 2], [3, 1]]);
  assert.deepEqual(plan(5, 340), [1, 1]);
  assert.deepEqual(plan(4, 0), [1, 1]);
});

test('a running cycle shows the step in hand, else the next one', () => {
  const snapshot = {t: 29, nodes: [node('a', 'done'), node('b', 'active'), node('c', 'todo')], next: [{check: 'c'}]};
  const v = view(running(snapshot));
  assert.deepEqual([v.tone, v.badge, v.title, v.stepKind, v.done, v.nodes.length, v.elapsedS],
    ['ok', '识别中', 'b 名', '正在做', 1, 3, 24]);
  const waiting = view(running({...snapshot, nodes: [node('a', 'done'), node('c', 'todo')]}));
  assert.deepEqual([waiting.title, waiting.stepKind], ['c 名', '接下来']);
});

test('broken data, errors, pauses and issues each get their own words', () => {
  const snapshot = {t: 9, nodes: [], issues: [{type: 'wrong_order', label: 'a', message: 'm'}]};
  assert.deepEqual([view(running(snapshot)).badge, view(running(snapshot)).tone], ['本轮有异常', 'warn']);
  assert.equal(view(running(snapshot, {paused: true})).badge, '已暂停');
  assert.equal(view({state: 'error', error: 'x'}).sub, 'x');
  assert.equal(view({state: 'loading'}).tone, 'off');
  assert.equal(view(running(snapshot), {now: T + 60000}).badge, '状态未知');
  const lost = view({state: 'disconnected', lastContactAgeS: 20, lastStatus: running(snapshot)});
  assert.deepEqual([lost.badge, lost.tone, lost.seenAt], ['Orin 断连', 'danger', T - 20000]);
  assert.equal(view({state: 'disconnected', lastStatus: null}).badge, '未连接');
  assert.equal(view({state: 'disconnected', lastStatus: null}, {station: {registered: true}}).badge, '待 PC 下发');
  assert.equal(view(null).badge, '未识别');
});

test('polling yields the same reminders as the event stream', () => {
  const issue = {type: 'wrong_order', label: 'a', message: 'm'};
  const lastCycle = {id: '1', startedAt: '2026-12-24T09:00:00+08:00'};
  const before = running({nodes: [], issues: []}, {lastCycle}), after = running({nodes: [], issues: [issue]}, {lastCycle});
  assert.deepEqual(remindersBetween(before, after), [reminderOf({...issue, type: 'issue', issue: 'wrong_order'})]);
  assert.equal(remindersBetween(before, after)[0].text, '顺序错误：m');
  assert.deepEqual(remindersBetween(after, after), []);
  assert.deepEqual(remindersBetween(null, after), []);
  const closed = {state: 'running', cycle: null, lastCycle: {id: '2', startedAt: '2026-12-24T09:10:00+08:00', result: 'ok', durationS: 10, endReason: 'complete'}};
  assert.deepEqual(remindersBetween(after, closed), [reminderOf({type: 'cycle_closed', ...closed.lastCycle})]);
  assert.deepEqual(remindersBetween({state: 'disconnected'}, closed), []);
  assert.equal(reminderOf({type: 'state'}), null);
  // a cycle that ended while Orin was out of contact is told when it is back
  assert.equal(remindersBetween({state: 'disconnected', lastStatus: after}, closed)[0].cycle, '2');
  assert.deepEqual(remindersBetween(closed, {state: 'disconnected', lastStatus: closed}), []);
});

test('a lost camera is reported and never shown as recognising', () => {
  const lost = running({nodes: [node('a', 'active')], issues: []}, {source: {state: 'reconnecting', error: '读帧失败'}});
  assert.deepEqual([view(lost).tone, view(lost).badge], ['danger', '相机中断']);
  assert.match(remindersBetween(running(null), lost)[0].text, /相机/);
  assert.deepEqual(remindersBetween(lost, lost), []);
});

test('event and poll tell the same thing once; a new cycle may repeat an issue', () => {
  const told = new Set(), issue = reminderOf({type: 'issue', issue: 'wrong_order', label: 'a', message: 'm'});
  const closed = reminderOf({type: 'cycle_closed', id: 'c1', result: 'ng', durationS: 1, endReason: 'complete'});
  assert.equal(untold(told, [issue, closed, issue]).length, 2);
  assert.equal(untold(told, [issue, closed]).length, 0);
  forgetIssues(told);
  assert.deepEqual(untold(told, [issue, closed]), [issue]);
});

test('a long range without recent cycles draws the stretch that has them', () => {
  const rows = Array.from({length: 100}, (_, i) => ({...day(1, i === 20 ? 3 : 0), bucket: `d${i}`}));
  const {rows: drawn, note} = windowTrend(rows);
  assert.equal(drawn.at(-1).bucket, 'd20');
  assert.match(note, /之后没有轮/);
});
