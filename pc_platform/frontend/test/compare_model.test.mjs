import test from 'node:test';
import assert from 'node:assert/strict';
import {caseTags, cell, changeText, frameRows, observationDiffs, pct, runProgress} from '../models/compare_model.mjs';

test('cells and change wording', () => {
  assert.equal(cell({state: 'done', completedAt: 12.34}), '已完成 · 12.3 秒');
  assert.equal(cell({state: 'candidate', completedAt: null}), '候选');
  assert.equal(cell(null), '（没有这个节点）');
  assert.equal(changeText({change: 'state', direction: 'less'}), '离完成更远');
  assert.equal(changeText({change: 'time', shift_s: -1.24}), '完成时刻早 1.2 秒');
  assert.equal(changeText({change: 'time'}), '完成与否不同');
  assert.equal(changeText({change: null}), '');
  assert.equal(pct(1), '100%');
  assert.equal(pct(0.8123), '81.2%');
  assert.equal(pct(null), '—');
});

test('only observations that differ are listed, and frame rows put changes and low agreement first', () => {
  const diffs = observationDiffs([
    {check: 'a', onlyA: [], onlyB: [], matched: [{startShift_s: 0.2, endShift_s: 0.1}]},
    {check: 'b', onlyA: [], onlyB: [], matched: [{startShift_s: 0.9, endShift_s: 0}]},
    {check: 'c', onlyA: [{id: 'c-1'}], onlyB: [], matched: []}]);
  assert.deepEqual(diffs.map(d => [d.check, d.moved.length]), [['b', 1], ['c', 0]]);
  const rows = frameRows([{check: 'same', knownAgreement: 1}, {check: 'low', knownAgreement: 0.7, trueToFalse: 3},
    {check: 'mid', knownAgreement: 0.9, becameUnknown: 1}, {check: 'new', onlyIn: 'b'}]);
  assert.deepEqual(rows.map(r => [r.check, r.changed]), [['low', true], ['mid', true], ['new', true], ['same', false]]);
});

test('case tags summarise a comparison', () => {
  assert.deepEqual(caseTags({identical: true}), [{text: '结果完全一致', tone: 'ok'}]);
  const tags = caseTags({identical: false, verdictChanged: true, nodesChanged: 2, moreDone: 0, lessDone: 1,
    observationsOnlyA: 1, observationsOnlyB: 0, issuesAdded: 1, issuesRemoved: 0, lowestAgreement: {check: 'dip', knownAgreement: 0.75}});
  assert.deepEqual(tags.map(t => t.text), ['整体结论变化', '2 个检查项变化', '1 个离完成更远', '片段：基准独有 1，候选独有 0',
    '问题：新增 1，消失 0', '逐帧一致率最低 75.0%（dip）']);
  assert.deepEqual(caseTags({identical: false, nodesChanged: 0, observationsOnlyA: 0, observationsOnlyB: 0}).map(t => t.text),
    ['只有逐帧条件有细微变化']);
  assert.deepEqual(runProgress({baselineRun: {status: 'done'}, candidateRun: {status: 'running', stage: 'facts', progress: 0.42}}),
    {a: '完成', b: '提取画面信息 42%'});
  assert.deepEqual(runProgress({baselineRun: {status: 'done'}, candidateRun: {status: 'missing'}}),
    {a: '完成', b: '已删除'});
});
