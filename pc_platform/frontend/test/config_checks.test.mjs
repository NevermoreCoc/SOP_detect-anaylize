import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {checkCounts, checkSummary, configChecks, messageCheck, messageObject} from '../models/config_checks.mjs';

const recipe = {
  roles: {pen: '油漆笔', couplings: '接头'},
  objects: {pen: '油漆笔', can: '油漆罐', coupling: '接头', spare: '备用'},
  cards: [
    {id: 'c6', title: '6 · 蘸漆并作标记', checks: [
      {id: 'dip', title: '蘸漆', targets: 'pen', recognition: {frame: [{held: {anyOf: ['pen']}}, {inRegion: {subject: 'pen', region: {of: 'can'}}}]}},
      {id: 'mark', title: '接头标记', targets: 'couplings', recognition: {frame: [{contact: {from: ['pen'], to: ['coupling']}}], evidenceLevel: 'accepted'}},
      {id: 'indicator', title: '指示器标记', targets: 'pen', evidenceSources: ['manual']},
      {id: 'inspect', title: '两圈检查', targets: 'empty'},
    ]},
  ],
};
const binding = {roles: {pen: ['pen'], couplings: ['coupling_A', 'coupling_B'], empty: []},
  objects: {pen: {model: 'parts', classes: ['paint_pen']}, can: {model: 'parts', classes: []}, coupling: {model: 'parts', classes: ['coupling']}}};

test('server messages point at the check or binding object they are about', () => {
  const ids = new Set(['dip', 'mark-couplings']);
  assert.equal(messageCheck('dip 的去抖帧数必须为正整数', ids), 'dip');
  assert.equal(messageCheck('mark-couplings：只能识别出是“couplings”中的某一个', ids), 'mark-couplings');
  assert.equal(messageCheck('[recipe] dip 引用的对象 x 未声明', ids), 'dip');
  assert.equal(messageCheck('互斥组 g 只有一个成员', ids), null);
  assert.equal(messageObject('绑定对象 pen 引用了未登记的模型 x'), 'pen');
  assert.equal(messageObject('对象 coupling 的身份规则无效或指向未绑定的目标'), 'coupling');
});

test('the checklist puts server messages first, then gaps and notes, each with where to fix it', () => {
  const items = configChecks(recipe, binding, {errors: ['dip 的去抖帧数必须为正整数'], warnings: ['对象 coupling 的身份规则无效']});
  assert.deepEqual(items[0], {severity: 'error', text: '6 蘸漆 的去抖帧数必须为正整数', goto: {check: 'dip', card: 'c6'}},
    'a server message names the step, not its id');
  assert.deepEqual(items[1].goto, {bindingTab: 'identity', object: 'coupling'});
  const texts = items.map(i => `${i.severity}:${i.text}`);
  assert.ok(texts.includes('gap:6 两圈检查：未配置识别方式，只能人工确认'));
  assert.ok(!texts.some(t => t.includes('指示器标记：未配置识别')), 'manual-only by design is not a gap');
  assert.ok(texts.includes('note:6 指示器标记：按设计只认人工确认'));
  assert.ok(texts.includes('note:1 个检查项的识别未验收，结果只作候选、需人工确认：6 蘸漆'), 'one line for all candidate checks; accepted ones are left out');
  assert.ok(texts.some(t => t.startsWith('gap:6 两圈检查：目标角色')), 'a role without targets');
  const can = items.find(i => i.text.includes('“油漆罐”已映射'));
  assert.deepEqual([can.severity, can.goto], ['gap', {bindingTab: 'mapping', object: 'can'}]);
  assert.ok(texts.includes('note:对象“备用”没有被任何识别配置使用，也没有映射'));
  assert.deepEqual(checkCounts(items), {errors: 1, gaps: 4, notes: 3});
  assert.equal(checkSummary(items), '1 个错误 · 4 项待补 · 3 条说明');
  assert.equal(checkSummary([]), '没有发现问题');
});

test('the published oil-tank recipe and binding', () => {
  const load = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
  const items = configChecks(load('../../backend/app/recipes/oil-tank/v4.json'),
    load('../../backend/app/bindings/oil-tank-station40-reference/v3.json'), {});
  assert.equal(checkCounts(items).errors, 0);
  assert.ok(items.some(i => i.text.startsWith('0 ') && i.text.includes('未配置识别')), 'the inspection laps have no recognition yet');
  assert.ok(items.every(i => i.goto), 'every item says where to fix it');
});
