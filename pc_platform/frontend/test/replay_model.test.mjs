import test from 'node:test';
import assert from 'node:assert/strict';
import {alertsBetween, boundaries, findings, jumpTarget, keyAction, notDoneReason, rulerTicks, snapPoints, snapTime, stepSpeed, summarize} from '../models/replay_model.mjs';

const node = (check, state, extra = {}) => ({check, name: check, target: null, observations: [],
  final: {state, kernelStatus: {status: 'x', reasons: []}}, ...extra});

const judgment = {
  nodes: [
    node('inspect', 'unsupported'),
    node('dip', 'done', {observations: ['dip-1']}),
    node('mark', 'candidate', {observations: ['mark-1', 'mark-2']}),
    node('mark', 'candidate', {target: 'B', observations: ['mark-2']}),
    node('indicator', 'review', {observations: ['ind-1'], final: {state: 'review', kernelStatus: {reasons: ['6 · 作标记：前置步骤可能发生在未观测时段']}}}),
  ],
  observations: [
    {id: 'dip-1', start_s: 10, end_s: 12, decision: 'accepted'},
    {id: 'mark-1', start_s: 20, end_s: 21, decision: 'candidate'},
    {id: 'mark-2', start_s: 30, end_s: 31, decision: 'wrong_order', message: '前置步骤未完成'},
    {id: 'ind-1', start_s: 40, end_s: 41, decision: 'review', message: '证据不足'},
  ],
  issues: [
    {type: 'missing_step', label: 'inspect', message: '缺少步骤：inspect'},
    {type: 'missing_step', label: 'mark', message: '缺少步骤：mark'},
    {type: 'wrong_order', label: 'mark', target_id: 'B', start_s: 30, end_s: 31, message: '前置步骤 dip 未完成'},
  ],
  rework: [{label: 'dip', start_s: 5, message: 'dip：已返工'}],
  uncertain: [{start_s: 0, end_s: 4, reason: '未覆盖的时间段'}, {start_s: 4, end_s: 5, reason: 'candidate'}, {start_s: 50, end_s: 56, reason: '未覆盖的时间段'}],
};

test('findings explain the verdict, worst first', () => {
  const list = findings(judgment);
  assert.equal(list[0].kind, 'wrong_order');
  assert.equal(list[0].node, 3, 'issue with a target opens the node of that target');
  assert.equal(list[0].t, 30);
  const missing = list.filter(f => f.kind === 'missing_step');
  assert.deepEqual(missing.map(f => f.node), [2, 3, 0], 'one line per node of a missing check, nodes without evidence last');
  assert.match(missing.find(f => f.node === 2).text, /候选证据（2 段）/);
  assert.equal(missing.find(f => f.node === 2).t, 20, 'jumps to the first evidence of the node');
  const review = list.find(f => f.kind === 'review');
  assert.equal(review.node, 4);
  assert.equal(review.text, '前置步骤可能发生在未观测时段');
  assert.equal(list.find(f => f.kind === 'rework').node, 1);
  const uncovered = list.find(f => f.kind === 'uncovered');
  assert.match(uncovered.text, /2 段、10\.0 秒/);
  assert.equal(list.at(-1).severity, 'info');
});

test('summary counts by tag', () => {
  assert.equal(summarize(findings(judgment)), '1 处顺序异常 · 3 个工步未完成 · 1 个工步待复核 · 有未覆盖时段 · 1 处返工');
  assert.equal(summarize([]), '');
});

test('not-done reasons per state', () => {
  assert.match(notDoneReason(node('a', 'manual')), /只认人工确认/);
  assert.match(notDoneReason(node('a', 'unsupported')), /未配置识别/);
  assert.match(notDoneReason(node('a', 'idle')), /没有检测到/);
});

test('alerts only for forward playback across an alerting start', () => {
  const obs = judgment.observations;
  assert.deepEqual(alertsBetween(obs, 29.5, 30.2).map(a => [a.id, a.severity, a.tag]), [['mark-2', 'error', '顺序异常']]);
  assert.deepEqual(alertsBetween(obs, 30, 30.3), [], 'already past the start');
  assert.deepEqual(alertsBetween(obs, 20, 35), [], 'a seek is not playback');
  assert.deepEqual(alertsBetween(obs, 31, 30), []);
  assert.equal(alertsBetween(obs, 39.9, 40.1)[0].severity, 'warn');
});

test('jumps between evidence edges inside the window', () => {
  const times = boundaries(judgment.observations, {start_s: 15, end_s: 35});
  assert.deepEqual(times, [20, 21, 30, 31]);
  assert.equal(jumpTarget(times, 20, 1), 21);
  assert.equal(jumpTarget(times, 20.02, 1), 21, 'small offsets do not stick at the current edge');
  assert.equal(jumpTarget(times, 25, -1), 21);
  assert.equal(jumpTarget(times, 20, -1), null);
  assert.equal(jumpTarget(times, 31, 1), null);
});

test('speed steps stay within the list', () => {
  assert.equal(stepSpeed(1, 1), 1.5);
  assert.equal(stepSpeed(4, 1), 4);
  assert.equal(stepSpeed(0.25, -1), 0.25);
  assert.equal(stepSpeed(3, -1), 0.5, 'unknown speed restarts from 1×');
});

test('keys map to player actions unless typing', () => {
  const key = (k, extra = {}) => keyAction({key: k, target: {tagName: 'BODY'}, ...extra});
  assert.deepEqual(key(' '), {type: 'toggle'});
  assert.deepEqual(key('ArrowLeft'), {type: 'seek', by: -0.1});
  assert.deepEqual(key('ArrowRight', {shiftKey: true}), {type: 'seek', by: 1});
  assert.deepEqual(key(']'), {type: 'jump', direction: 1});
  assert.deepEqual(key('+'), {type: 'speed', direction: 1});
  assert.equal(key('x'), null);
  assert.equal(key(' ', {target: {tagName: 'INPUT'}}), null);
  assert.equal(key('k', {ctrlKey: true}), null);
  assert.deepEqual(key(' ', {target: {tagName: 'VIDEO'}}), {type: 'toggle'}, 'the player handles keys on the video too');
});

test('timeline snapping: window ends and span edges, nearest within tolerance, Alt-free otherwise', () => {
  const w = {start_s: 150, end_s: 346};
  const points = snapPoints([{start_s: 160, end_s: 170.25, name: '紧固接头'}, {start_s: 170.25, end_s: 400, name: '蘸漆'},
    {start_s: 120, end_s: 155, name: '真值行', kind: '真值'}], w);
  assert.deepEqual(points.map(p => p.t), [150, 155, 160, 170.25, 346]);
  assert.equal(points.find(p => p.t === 170.25).label, '紧固接头 · 识别结束', 'the first label at a shared time is kept');
  assert.equal(points.find(p => p.t === 155).label, '真值行 · 真值完成');
  assert.deepEqual(snapTime(169.9, points, 0.5), {t: 170.25, point: points[3]});
  assert.deepEqual(snapTime(165, points, 0.5), {t: 165, point: null});
  assert.equal(snapTime(157.6, points, 3).t, 160, 'the nearer of two points wins');
});

test('ruler ticks: labelled majors far enough apart, minors between', () => {
  const ticks = rulerTicks({start_s: 150, end_s: 346}, 980);
  const majors = ticks.filter(t => t.major).map(t => t.t);
  assert.deepEqual(majors.slice(0, 3), [150, 165, 180]);
  assert.ok((majors[1] - majors[0]) / 196 * 980 >= 64);
  assert.equal(ticks[1].t, 153, 'a 15 s major step has 3 s minors');
  assert.ok(ticks.every(t => t.t >= 150 && t.t <= 346));
  assert.deepEqual(rulerTicks({start_s: 0, end_s: 0}, 900), []);
  assert.ok(rulerTicks({start_s: 0, end_s: 8}, 900).some(t => t.t === 0.5 || t.t === 1));
});
