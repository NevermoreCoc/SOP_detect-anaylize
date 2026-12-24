import test from 'node:test';
import assert from 'node:assert/strict';
import {activityOf, addFrame, closedNodes, currentCycle, cycleFrames, cycleOf, issueOf, lastSeenAt, linkOf, liveFrames, mergeIssues, newestCycle, phaseOf, problemSteps,
  recognitionLabel, standingIssues, syncIssues} from '../src/board/live_model.js';

const T = 1_000_000, EVERY = 3000;
const link = (status, extra = {}) => linkOf({status, polledAt: T, error: null, now: T, every: EVERY, ...extra});

test('issue events are read in both the current and the older Orin format', () => {
  const now = issueOf({type: 'issue', issue: 'wrong_order', label: 'wet-pad', target_id: null, message: 'm'});
  const old = issueOf({type: 'wrong_order', label: 'wet-pad', target_id: null, message: 'm'});
  assert.deepEqual(now, {kind: 'wrong_order', label: 'wet-pad', target: null, message: 'm'});
  assert.deepEqual(old, now);
  for (const type of ['state', 'cycle_started', 'step_done', 'camera_lost']) assert.equal(issueOf({type}), null);
});

test('steps not reached yet never raise an alert while the cycle runs', () => {
  assert.equal(issueOf({type: 'missing_step', message: 'm'}), null);
  assert.equal(issueOf({type: 'issue', issue: 'incomplete_requirement', message: 'm'}), null);
  const snapshot = {issues: [{type: 'missing_step', label: 'a'}, {type: 'wrong_order', label: 'b', message: 'x'}]};
  assert.deepEqual(standingIssues(snapshot).map(i => i.label), ['b']);
  assert.deepEqual(standingIssues(null), []);
});

test('the same issue from a snapshot and from its event is listed once', () => {
  const event = issueOf({type: 'issue', issue: 'wrong_order', label: 'b', message: 'x'});
  const first = mergeIssues([], standingIssues({issues: [{type: 'wrong_order', label: 'b', message: 'x'}]}), T);
  assert.equal(first.added, true);
  const again = mergeIssues(first.alerts, [event], T + 1);
  assert.equal(again.added, false);
  assert.equal(again.alerts, first.alerts);
  assert.equal(mergeIssues(first.alerts, [{...event, message: 'y'}], T).alerts.length, 2);
});

test('a long list never raises the same issues again', () => {
  const issues = Array.from({length: 40}, (_, i) => ({type: 'wrong_order', label: `s${i}`, message: 'x'}));
  const first = syncIssues([], {issues}, T);
  assert.deepEqual([first.added, first.alerts.length], [true, 40]);
  assert.equal(syncIssues(first.alerts, {issues}, T + 1).added, false);
});

test('an issue the kernel withdrew after a redo leaves the list', () => {
  const a = {type: 'wrong_order', label: 'a', message: 'x'}, b = {...a, label: 'b'};
  const {alerts} = syncIssues([], {issues: [a, b]}, T);
  assert.deepEqual(syncIssues(alerts, {issues: [b]}, T).alerts.map(i => i.label), ['b']);
  assert.equal(syncIssues(alerts, {nodes: []}, T).alerts, alerts);   // a runtime that sends no issues
});

test('link: old or missing data is never reported as ok', () => {
  assert.equal(link(null), 'loading');
  assert.equal(link(null, {error: 'x'}), 'offline');
  assert.equal(link({state: 'running'}), 'ok');
  assert.equal(link({state: 'running'}, {now: T + EVERY + 15000}), 'ok');
  assert.equal(link({state: 'running'}, {now: T + EVERY + 15001}), 'offline');
  assert.equal(link({state: 'disconnected', lastStatus: {}}), 'lost');
  assert.equal(link({state: 'disconnected', lastStatus: null}), 'waiting');
});

test('last seen time comes from the contact age, or from the last good poll', () => {
  const silent = {state: 'disconnected', lastContactAgeS: 20};
  assert.equal(lastSeenAt('lost', silent, T), T - 20000);
  assert.equal(lastSeenAt('lost', {state: 'disconnected'}, T), null);
  assert.equal(lastSeenAt('offline', {state: 'running'}, T), T);
  assert.equal(lastSeenAt('offline', silent, T), T - 20000);
  assert.equal(lastSeenAt('offline', null, null), null);
  assert.equal(lastSeenAt('ok', {}, T), null);
});

test('a paused runtime is not shown as recognising', () => {
  assert.equal(activityOf({state: 'running', paused: true}), 'paused');
  assert.equal(recognitionLabel({state: 'running', paused: true}), '已暂停');
  assert.equal(recognitionLabel({state: 'running', source: {state: 'reconnecting'}}), '相机中断');
  assert.equal(activityOf({state: 'running', source: {state: 'streaming'}}), 'running');
  assert.equal(recognitionLabel({state: 'running', paused: false}), '识别中');
  assert.equal(recognitionLabel({state: 'stopped', paused: true}), '未识别');
});

const base = {polledAt: T, link: 'ok', pushed: null, connected: true, closed: null, now: T};
const running = (snapshot, extra = {}) => ({state: 'running', cycle: {state: 'running', snapshot}, ...extra});

test('pushed snapshot wins while fresh; otherwise the poll decides', () => {
  const pushed = {data: 'sse', at: T};
  assert.equal(currentCycle({...base, status: running('poll'), pushed}).snapshot, 'sse');
  assert.equal(currentCycle({...base, status: running('poll'), pushed, connected: false}).snapshot, 'poll');
  assert.equal(currentCycle({...base, status: running('poll'), pushed, now: T + 10001}).snapshot, 'poll');
  assert.deepEqual(currentCycle({...base, status: {state: 'running', cycle: {state: 'idle'}}, pushed, now: T + 10001}),
    {snapshot: null, running: false});
  assert.equal(currentCycle({...base, status: {state: 'stopped'}, pushed}).running, false);
  assert.deepEqual(currentCycle({...base, status: {...running('poll'), state: 'error'}, pushed}), {snapshot: 'poll', running: true});
  assert.equal(currentCycle({...base, status: {state: 'error', cycle: {state: 'idle'}}, pushed}).running, false);
});

test('a clearly later heartbeat without a cycle beats the last pushed snapshot', () => {
  const pushed = {data: 'sse', at: T}, idle = {state: 'running', cycle: {state: 'idle'}};
  const at = ms => ({...base, status: idle, pushed, polledAt: T + ms, now: T + ms});
  assert.equal(currentCycle(at(1000)).running, true);    // the heartbeat may be a little older than the push
  assert.equal(currentCycle(at(4000)).running, false);
  const lost = {state: 'disconnected', lastStatus: idle, lastContactAgeS: 20};
  assert.equal(currentCycle({...base, link: 'lost', status: lost, pushed, polledAt: T + 30000}).running, false);
  assert.equal(currentCycle({...base, link: 'lost', status: lost, pushed, polledAt: T + 21000}).running, true);
});

test('a heartbeat from before the close does not bring the closed cycle back', () => {
  const closed = {id: 'n2', startedAt: '2026-12-24T09:10:00+08:00', at: T - 100};
  const before = running('old', {lastCycle: {id: 'n1', startedAt: '2026-12-24T09:00:00+08:00'}});
  assert.equal(currentCycle({...base, status: before, closed}).running, false);
  const next = running('new', {lastCycle: {id: 'n2', startedAt: '2026-12-24T09:10:00+08:00'}});
  assert.equal(currentCycle({...base, status: next, closed}).snapshot, 'new');
  // Orin restarted and forgot its last cycle: after a few seconds its word counts again.
  assert.equal(currentCycle({...base, polledAt: T + 11000, now: T + 11000, status: running('new'), closed}).snapshot, 'new');
});

test('after Orin is lost the last known steps stay available, to be shown as old', () => {
  const status = {state: 'disconnected', lastStatus: running('last')};
  assert.deepEqual(currentCycle({...base, link: 'lost', status}), {snapshot: 'last', running: true});
  assert.deepEqual(currentCycle({...base, link: 'offline', status}), {snapshot: 'last', running: true});
  assert.deepEqual(currentCycle({...base, link: 'offline', status: null}), {snapshot: null, running: false});
});

test('phase: broken data beats instructions, a new cycle beats the old result', () => {
  const p = o => phaseOf({link: 'ok', activity: 'running', running: false, last: null, ...o});
  assert.equal(p({link: 'lost', running: true, last: {}}), 'lost');
  assert.equal(p({link: 'offline', running: true}), 'offline');
  assert.equal(p({running: true, last: {}}), 'running');
  assert.equal(p({running: true, activity: 'paused'}), 'paused');
  assert.equal(p({last: {}}), 'result');
  for (const activity of ['stopped', 'error', 'loading']) assert.equal(p({last: {result: 'ok'}, activity}), 'stopped');
  assert.equal(p({last: {}, activity: 'paused'}), 'paused');
  assert.equal(p({last: {}, running: true, activity: 'camera'}), 'camera');
  assert.equal(p({}), 'ready');
  assert.equal(p({activity: 'error'}), 'stopped');
});

test('an NG names its failed steps with the kind of issue', () => {
  const cycle = {result: 'ng', issues: [{type: 'missing_step', label: 'a', message: '缺少步骤：甲'},
    {type: 'wrong_order', label: 'b', target_id: 'B', message: '乙早做'}, {type: 'missing_step', label: 'c'}],
  steps: [{check: 'a', target: null, name: '甲', outcome: 'failed', reason: '没有观察到'},
    {check: 'b', target: 'A', name: '乙 A', outcome: 'done'}, {check: 'b', target: 'B', name: '乙 B', outcome: 'failed'},
    {check: 'c', target: null, name: '丙', outcome: 'uncertain'}]};
  assert.deepEqual(problemSteps(cycle).map(p => [p.name, p.kind, p.reason]),
    [['甲', '漏步', '没有观察到'], ['乙 B', '顺序错误', '乙早做']]);
  assert.deepEqual(problemSteps({...cycle, result: 'review'}).map(p => [p.name, p.kind]), [['丙', null]]);
  assert.deepEqual(problemSteps({...cycle, result: 'ok'}), []);
  assert.deepEqual(problemSteps({result: 'ng', steps: [], issues: [{type: 'wrong_order', message: '顺序不符'}]})
    .map(p => p.name), ['顺序不符']);
  assert.deepEqual(problemSteps({id: 'x', result: 'ng'}), []);
  assert.deepEqual(closedNodes(cycle).map(n => n.field), ['failed', 'done', 'failed', 'confirm']);
});

test('the newest finished cycle is chosen whatever arrived last', () => {
  const a = {id: 'a', startedAt: '2026-12-24T09:00:00+08:00'}, b = {id: 'b', startedAt: '2026-12-24T09:10:00+08:00'};
  assert.equal(newestCycle(b, null, a).id, 'b');
  assert.equal(newestCycle(null, undefined), null);
  assert.ok(newestCycle({...a}, {...a, steps: []}).steps);   // same cycle: the one with its steps
});

test('key frames: only the running cycle, the newest version, time counted from the start of the cycle', () => {
  const polled = {cycle: 'ab-2', frames: {'a': {t: 12, v: 5}, 'b@p': {t: 30, v: 6}}};
  let pushed = addFrame(null, {cycle: 'ab-1', key: 'old', t: 3, v: 1});
  pushed = addFrame(pushed, {cycle: 'ab-2', key: 'a', t: 14, v: 7});
  assert.deepEqual(Object.keys(pushed.frames), ['a']);   // the next cycle starts empty
  const frames = liveFrames('s1', {key: 'ab-2', start: 10}, polled, pushed);
  assert.deepEqual([frames.size, frames.get('a').at, frames.get('b@p').at], [2, 4, 20]);
  assert.equal(frames.get('b@p').url, '/api/board/stations/s1/live/keyframes/ab-2/b__p.jpg?v=6');
  assert.match(frames.get('a').url, /v=7$/);
  assert.equal(liveFrames('s1', {key: 'ab-2', start: 10}, pushed, polled).get('a').v, 7);   // whatever the order
  assert.equal(liveFrames('s1', {key: 'ab-3', start: 10}, polled, pushed).size, 0);
  assert.equal(liveFrames('s1', {key: null, start: null}, polled).size, 0);                 // older Orin
  assert.equal(liveFrames('s1', {key: 'ab-2', start: null}, polled).get('a').at, null);     // no start: no made-up time
});

test('the start time belongs to the same cycle as the snapshot', () => {
  const status = {cycle: {cycleKey: 'ab-1', start: 100}};
  assert.deepEqual(cycleOf(status, {cycleKey: 'ab-1'}), {key: 'ab-1', start: 100});
  assert.deepEqual(cycleOf(status, {cycleKey: 'ab-2'}), {key: 'ab-2', start: null});
  assert.deepEqual(cycleOf({lastStatus: status}, null), {key: 'ab-1', start: 100});
  assert.deepEqual(cycleOf({cycle: {start: 5}}, {}), {key: null, start: 5});
});

test('key frames of a finished cycle come from its record', () => {
  assert.equal(cycleFrames(null).size, 0);
  const cycle = {id: 'c1', window: {start_s: 50}, keyframes: {a: {t: 61.5, file: 'a.jpg'}}};
  const frame = cycleFrames(cycle).get('a');
  assert.equal(frame.at, 11.5);
  assert.ok(frame.url.includes('c1'));
});
