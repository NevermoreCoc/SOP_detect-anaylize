import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {applyStep, atomErrors, checksOf, formFromCheck, initialForm, sentence, similarAtoms, stepProblems, suggestedRequires} from '../models/step_wizard.mjs';

const json = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const recipe = json('../../backend/app/recipes/oil-tank/v4.json');
const binding = json('../../backend/app/bindings/oil-tank-station40-reference/v3.json');
const library = json('../../backend/config/atoms/library.v1.json');
const ctx = {recipe, binding, atoms: library.atoms, subjects: library.subjects};
const check = id => checksOf(recipe).find(x => x.check.id === id).check;

test('a sentence says what the step asks for, after what, and how it is judged', () => {
  assert.equal(sentence(check('tighten-couplings'), ctx),
    '「安装接头组件」在同一位置完成后，用紧固件对 接头A、接头B 各做一次「紧固」；由画面识别（结果需复核，验收后才算数）。');
  assert.match(sentence(check('dip'), ctx), /累计做够 \d+ 次「蘸取材料」/);
  assert.match(sentence(check('inspect-body'), ctx), /^任何时候都可以/);
  assert.match(sentence(check('mark-indicator'), ctx), /只认人工确认|识别/);
});

test('a new action that looks like one already in the library is pointed out', () => {
  assert.deepEqual(similarAtoms('安装', library.atoms).map(a => a.id), ['assemble.install']);
  assert.deepEqual(similarAtoms('拧紧', library.atoms), [], 'different words: no false hint');
  assert.deepEqual(similarAtoms('', library.atoms), []);
  assert.deepEqual(atomErrors({name: '安装', unit: '处', mode: 'coverage', subject: 'part'}, library), ['动作库里已有“安装”，直接选用即可']);
  assert.deepEqual(atomErrors({name: '涂抹硅脂', unit: '处', mode: 'coverage', subjectName: '硅脂'}, library), []);
  assert.equal(atomErrors({name: '涂抹硅脂', unit: '', mode: 'x'}, library).length, 3);
});

test('the guide refuses a step the kernel could not tell apart, and other mistakes', () => {
  const form = {...initialForm(ctx, {atom: 'fastener.tighten'}), title: '再紧一次', role: 'couplings', subject: 'fastener'};
  assert.match(stepProblems(form, ctx).errors.join(), /完全相同，判定时分不清/);
  assert.deepEqual(stepProblems({...form, title: '', role: 'nope'}, ctx).errors.slice(0, 2), ['请填写工步名称', '请选择在哪些位置做']);
  const fresh = {...form, roleMode: 'new', newRoleName: '指示器O型圈槽', newTargets: '槽位1\n槽位1'};
  assert.match(stepProblems(fresh, ctx).errors.join(), /不能重复/);
  assert.match(stepProblems({...fresh, newTargets: '槽位1', scope: 'same_target'}, ctx).errors.join(), /同一位置完成即可/);
  assert.deepEqual(stepProblems({...fresh, newTargets: '槽位1'}, ctx).errors, []);
  assert.match(stepProblems({...fresh, newTargets: '槽位1', requires: []}, ctx).warnings.join(), /任何时候做都算/);
});

test('applying adds the card, the step, a new position group in both recipe and binding, and copies recognition', () => {
  const lastCard = recipe.cards.at(-1).id;
  const form = {...initialForm(ctx, {atom: 'assemble.install', after: recipe.cards[2].id}), title: '安装指示器O型圈', subject: 'seal',
    roleMode: 'new', newRoleName: '指示器O型圈槽', newTargets: '指示器O型圈槽', cardTitle: '3a 安装指示器O型圈',
    recognition: 'copy:install-seal'};
  assert.deepEqual(form.requires, suggestedRequires(recipe, recipe.cards[2].id), 'pre-ticked: the steps of the card it follows');
  const out = applyStep(form, ctx);
  assert.equal(out.recipe.cards[3].title, '3a 安装指示器O型圈', 'inserted right after the chosen card');
  assert.equal(out.recipe.cards.at(-1).id, lastCard);
  const added = out.recipe.cards[3].checks[0];
  assert.deepEqual([added.id, added.targets, added.requirement], [out.checkId, 'role_1', {type: 'coverage'}]);
  assert.deepEqual(added.requires, [{from: form.requires, scope: 'all'}]);
  assert.equal(out.recipe.roles.role_1, '指示器O型圈槽');
  assert.deepEqual(out.binding.roles.role_1, ['target_1']);
  assert.equal(out.binding.targetNames.target_1, '指示器O型圈槽');
  assert.equal(added.recognition.evidenceLevel, 'candidate');
  assert.equal(added.recognition.acceptance, undefined, 'an acceptance record never travels with a copy');
  assert.equal(recipe.cards.length + 1, out.recipe.cards.length);
  assert.equal(recipe.roles.role_1, undefined, 'the originals are untouched');
  const into = applyStep({...initialForm(ctx, {atom: 'surface.wipe', card: recipe.cards[0].id}), title: '再擦一次', subject: 'cleaning_pad',
    role: 'seal', mode: 'count', count: 2}, ctx);
  assert.deepEqual(into.recipe.cards[0].checks.at(-1).requirement, {type: 'count', count: 2});
  assert.equal(into.recipe.cards.length, recipe.cards.length);
});

test('node quick actions: a follow-up step depends on exactly that step, and a copy must differ before it is added', () => {
  const after = initialForm(ctx, {after: 'seal', requires: ['wipe-seal']});
  assert.deepEqual([after.after, after.requires, after.cardMode], ['seal', ['wipe-seal'], 'new']);
  const copy = formFromCheck(ctx, 'mark-couplings');
  assert.deepEqual([copy.atom, copy.subject, copy.role, copy.card, copy.cardMode, copy.recognition],
    [check('mark-couplings').atom, check('mark-couplings').subject, check('mark-couplings').targets, 'mark', 'existing', 'copy:mark-couplings']);
  assert.deepEqual([copy.requires, copy.scope], [['dip'], 'all'], 'the all-scope prerequisite group is kept');
  assert.match(copy.title, /（副本）$/);
  assert.match(stepProblems(copy, ctx).errors.join(), /完全相同/, 'an unchanged copy is refused');
  const moved = {...copy, roleMode: 'new', newRoleName: '接头C', newTargets: '接头C'};
  assert.deepEqual(stepProblems(moved, ctx).errors, []);
  assert.equal(applyStep(moved, ctx).recipe.cards.find(c => c.id === 'mark').checks.length, 4);
  assert.equal(formFromCheck(ctx, 'nope').atom, '', 'an unknown step falls back to an empty form');
});
