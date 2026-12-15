// New-step guide and new-action form (dialogs). Logic and checks are in step_wizard.mjs.
import {MODE_TEXT, applyStep, atomErrors, checksOf, initialForm, sentence, similarAtoms, stepProblems, suggestedRequires} from '../models/step_wizard.mjs';

const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} }};

function dialog(id) {
  let d = document.getElementById(id);
  if (!d) { d = document.createElement('dialog'); d.id = id; d.className = 'dialog wizard-dialog'; document.body.append(d); }
  return d;
}

// ── new step ─────────────────────────────────────────────────────────────────
// ctx: recipe(), binding(), library() {atoms, subjects}, apply({recipe, binding, cardId, checkId}, position), newAtom()
let W = null;

export function openStepWizard(ctx, preset = {}) {
  const library = ctx.library();
  W = {ctx, preset, form: preset.form || initialForm({recipe: ctx.recipe(), atoms: library.atoms}, preset)};
  render();
  dialog('step-dialog').showModal();
}

function data() {
  const library = W.ctx.library();
  return {recipe: W.ctx.recipe(), binding: W.ctx.binding(), atoms: library.atoms, subjects: library.subjects};
}

function render() {
  const d = dialog('step-dialog'), {recipe, binding, atoms, subjects} = data(), f = W.form;
  const option = (value, label, selected) => `<option value="${esc(value)}" ${String(value) === String(selected) ? 'selected' : ''}>${esc(label)}</option>`;
  const roleLabel = role => `${recipe.roles[role]} · ${(binding.roles?.[role] || []).map(t => binding.targetNames?.[t] || t).join('、') || '未对应具体位置'}`;
  const recognized = checksOf(recipe).filter(x => x.check.recognition);
  d.innerHTML = `<form class="wizard" id="wz-form" novalidate>
    <header class="wizard-head"><h2>新增工步</h2><p class="micro">按顺序回答 5 个问题，右侧实时预览加进去以后的样子；有红色问题时不能添加。添加后可以按 Ctrl+Z 撤销。</p></header>
    <div class="wizard-body"><div class="wizard-steps">
      <section><h3><span>1</span>做什么</h3>
        <label class="field">动作<select name="atom"><option value="">请选择</option>${Object.entries(atoms).map(([id, a]) => option(id, a.name, f.atom)).join('')}</select></label>
        <p class="micro" id="wz-atom-note">${esc(atoms[f.atom]?.description || '')}</p>
        <button type="button" class="link" id="wz-new-atom">库里没有这个动作？新建动作…</button>
        <label class="field">工步名称<input name="title" value="${esc(f.title)}" placeholder="如：安装指示器O型圈"></label></section>
      <section><h3><span>2</span>对什么、在哪里</h3>
        <label class="field">用什么／操作什么<select name="subject"><option value="">请选择</option>${Object.entries(subjects).map(([id, n]) => option(id, n, f.subject)).join('')}</select></label>
        <div class="radios"><label class="inline"><input type="radio" name="roleMode" value="existing" ${f.roleMode !== 'new' ? 'checked' : ''}> 已有的位置</label>
          <label class="inline"><input type="radio" name="roleMode" value="new" ${f.roleMode === 'new' ? 'checked' : ''}> 新的位置</label></div>
        <label class="field" data-show="existing">在哪些位置<select name="role">${Object.keys(recipe.roles || {}).map(role => option(role, roleLabel(role), f.role)).join('')}</select></label>
        <div data-show="new"><label class="field">位置组名称<input name="newRoleName" value="${esc(f.newRoleName)}" placeholder="如：指示器O型圈槽"></label>
          <label class="field">具体位置（每行一个；有 A／B 两处就写两行）<textarea name="newTargets" rows="2" placeholder="如：指示器O型圈槽">${esc(f.newTargets)}</textarea></label></div></section>
      <section><h3><span>3</span>怎样算完成</h3>
        <div class="radios">${Object.entries(MODE_TEXT).map(([v, t]) => `<label class="inline"><input type="radio" name="mode" value="${v}" ${f.mode === v ? 'checked' : ''}> ${t}</label>`).join('')}</div>
        <label class="field" data-show="count">要做几次<input name="count" type="number" min="1" step="1" value="${esc(f.count)}"></label></section>
      <section><h3><span>4</span>放在哪、在谁之后</h3>
        <div class="radios"><label class="inline"><input type="radio" name="cardMode" value="new" ${f.cardMode === 'new' ? 'checked' : ''}> 新的工序卡片</label>
          <label class="inline"><input type="radio" name="cardMode" value="existing" ${f.cardMode === 'existing' ? 'checked' : ''}> 放进已有卡片</label></div>
        <div data-show="newCard" class="field-row"><label class="field">卡片名称<input name="cardTitle" value="${esc(f.cardTitle)}" placeholder="如：3a 安装指示器O型圈"></label>
          <label class="field">放在这张卡片后面<select name="after">${recipe.cards.map(c => option(c.id, c.title, f.after)).join('')}</select></label></div>
        <label class="field" data-show="existingCard">放进<select name="card">${recipe.cards.map(c => option(c.id, c.title, f.card)).join('')}</select></label>
        <fieldset class="requires"><legend>必须在哪些步骤做完之后（不勾表示随时可做）</legend>
          ${recipe.cards.map(card => `<div class="req-card"><b>${esc(card.title)}</b>${card.checks.map(c => `<label class="inline"><input type="checkbox" name="requires" value="${esc(c.id)}" ${f.requires.includes(c.id) ? 'checked' : ''}> ${esc(c.title || c.id)}</label>`).join('')}</div>`).join('')}</fieldset>
        <div class="radios"><label class="inline"><input type="radio" name="scope" value="all" ${f.scope !== 'same_target' ? 'checked' : ''}> 前面的步骤全部完成</label>
          <label class="inline"><input type="radio" name="scope" value="same_target" ${f.scope === 'same_target' ? 'checked' : ''}> 同一位置完成即可（如接头A紧固后就能标记接头A）</label></div></section>
      <section><h3><span>5</span>怎么判断做完了</h3>
        <div class="radios"><label class="inline"><input type="radio" name="recognitionMode" value="none" ${f.recognition === 'none' ? 'checked' : ''}> 先只靠人工确认（之后可再配识别）</label>
          <label class="inline"><input type="radio" name="recognitionMode" value="copy" ${f.recognition !== 'none' ? 'checked' : ''} ${recognized.length ? '' : 'disabled'}> 照搬一个已有工步的识别方式</label></div>
        <label class="field" data-show="copy">照搬<select name="copyFrom">${recognized.map(x => option(x.check.id, `${x.card.title} · ${x.check.title || x.check.id}`, f.recognition.slice(5))).join('')}</select>
          <small>复制后在本步“识别配置”里把对象换成新零件；复制来的识别结果只算候选。</small></label></section>
    </div>
    <aside class="wizard-preview" id="wz-preview" aria-live="polite"></aside></div>
    <div class="dialog-actions"><button type="button" id="wz-cancel">取消</button><button class="primary" type="submit" id="wz-add">添加到工艺</button></div>
  </form>`;
  const form = d.querySelector('#wz-form');
  form.oninput = form.onchange = e => { read(form, e.target); refresh(form); };
  form.onsubmit = e => { e.preventDefault(); add(); };
  d.querySelector('#wz-cancel').onclick = () => d.close();
  d.querySelector('#wz-new-atom').onclick = () => openAtomForm(W.ctx, form.elements.title.value, atomId => {
    W.form.atom = atomId; W.form.title ||= W.ctx.library().atoms[atomId].name; render(); });
  refresh(form);
}

function read(form, changed) {
  const f = W.form, {recipe, atoms} = data();
  const value = name => form.elements[name]?.value ?? '';
  const radio = name => form.querySelector(`[name="${name}"]:checked`)?.value;
  const before = f.atom;
  Object.assign(f, {atom: value('atom'), title: value('title'), subject: value('subject'), roleMode: radio('roleMode'), role: value('role'),
    newRoleName: value('newRoleName'), newTargets: value('newTargets'), mode: radio('mode'), count: value('count'),
    cardMode: radio('cardMode'), cardTitle: value('cardTitle'), after: value('after'), card: value('card'),
    requires: [...form.querySelectorAll('[name="requires"]:checked')].map(x => x.value), scope: radio('scope'),
    recognition: radio('recognitionMode') === 'copy' ? `copy:${value('copyFrom')}` : 'none'});
  if (changed?.name === 'atom' && f.atom !== before) {           // a new action brings its usual object, way of completing and name
    const a = atoms[f.atom];
    if (a) {
      if (!f.title || Object.values(atoms).some(x => x.name === f.title)) form.elements.title.value = f.title = a.name;
      form.elements.subject.value = f.subject = a.defaultSubject;
      form.querySelector(`[name="mode"][value="${a.defaultMode}"]`).checked = true; f.mode = a.defaultMode;
      if (!form.elements.cardTitle.value) form.elements.cardTitle.value = f.cardTitle = a.name;
    }
  }
  if (changed?.name === 'after') {                                // following another card: depend on its steps
    f.requires = suggestedRequires(recipe, f.after);
    form.querySelectorAll('[name="requires"]').forEach(x => { x.checked = f.requires.includes(x.value); });
  }
}

function refresh(form) {
  const f = W.form, ctx = data(), {atoms} = ctx;
  const show = (key, on) => form.querySelectorAll(`[data-show="${key}"]`).forEach(el => { el.hidden = !on; });
  show('existing', f.roleMode !== 'new'); show('new', f.roleMode === 'new'); show('count', f.mode === 'count');
  show('newCard', f.cardMode === 'new'); show('existingCard', f.cardMode === 'existing'); show('copy', f.recognition !== 'none');
  form.querySelector('#wz-atom-note').textContent = atoms[f.atom]?.description || '';
  const {errors, warnings} = stepProblems(f, ctx);
  let preview = '';
  if (!errors.length) {
    const out = applyStep(f, ctx);
    const card = out.recipe.cards.find(c => c.id === out.cardId);
    const check = card.checks.find(c => c.id === out.checkId);
    const position = out.recipe.cards.indexOf(card);
    preview = `<div class="wz-card"><small>第 ${position + 1} 张卡片${f.cardMode === 'new' ? '（新）' : ''}</small><strong>${esc(card.title)}</strong>
        ${card.checks.map(c => `<div class="wz-check ${c.id === check.id ? 'new' : ''}">${esc(c.title || c.id)}${c.id === check.id ? ' <span class="tag next">新</span>' : ''}</div>`).join('')}</div>
      <p class="wz-sentence">${esc(sentence(check, {...ctx, recipe: out.recipe, binding: out.binding}))}</p>`;
  }
  form.querySelector('#wz-preview').innerHTML = `<h3>加进去以后</h3>${preview || '<p class="micro">先把左边的红色问题解决，这里就会显示预览。</p>'}
    ${errors.length ? `<ul class="wz-errors">${errors.map(m => `<li>${esc(m)}</li>`).join('')}</ul>` : ''}
    ${warnings.length ? `<ul class="wz-warnings">${warnings.map(m => `<li>${esc(m)}</li>`).join('')}</ul>` : ''}`;
  form.querySelector('#wz-add').disabled = errors.length > 0;
}

function add() {
  const ctx = data();
  if (stepProblems(W.form, ctx).errors.length) return;
  const out = applyStep(W.form, ctx);
  dialog('step-dialog').close();
  W.ctx.apply(out, W.preset.position);
}

// ── new action (library) ─────────────────────────────────────────────────────
// The library is shared by every recipe and lives in git: an action is added at once, never edited or removed here.
let A = null;

export function openAtomForm(ctx, name = '', done = null) {
  A = {ctx, done, form: {name: Object.values(ctx.library().atoms).some(a => a.name === name) ? '' : name, description: '', unit: '处',
    mode: 'coverage', subject: '', subjectName: '', by: remember.get('sop-confirm-by')}, error: '', saving: false};
  renderAtom();
  dialog('atom-dialog').showModal();
}

function renderAtom() {
  const d = dialog('atom-dialog'), library = A.ctx.library(), f = A.form;
  d.innerHTML = `<form class="run-form" id="at-form" novalidate><h2>新建动作</h2>
    <p class="micro">动作库是所有工艺共用的“动词表”。添加后立即生效，写入 <code>config/atoms/library.v1.json</code>（要提交到 git），页面上不能修改或删除，所以请先看看下面有没有相近的已有动作。</p>
    <label class="field">动作名称<input name="name" value="${esc(f.name)}" placeholder="如：涂抹硅脂"></label>
    <div id="at-similar"></div>
    <label class="field">一句话说明<input name="description" value="${esc(f.description)}" placeholder="如：在密封圈上涂一层硅脂"></label>
    <label class="field">常用的操作对象<select name="subject"><option value="">＋ 新的对象…</option>${Object.entries(library.subjects).map(([id, n]) => `<option value="${esc(id)}" ${id === f.subject ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>
    <label class="field" data-show="subjectName">新对象名称<input name="subjectName" value="${esc(f.subjectName)}" placeholder="如：硅脂"></label>
    <div class="radios">${Object.entries(MODE_TEXT).map(([v, t]) => `<label class="inline"><input type="radio" name="mode" value="${v}" ${f.mode === v ? 'checked' : ''}> 通常${t}</label>`).join('')}</div>
    <div class="field-row"><label class="field">计数单位<input name="unit" value="${esc(f.unit)}" placeholder="处 / 次 / 圈"></label>
      <label class="field">添加人<input name="by" value="${esc(f.by)}"></label></div>
    <div class="atom-tile preview-tile" id="at-preview"></div>
    <ul class="wz-errors" id="at-errors"></ul>
    <div class="dialog-actions"><button type="button" id="at-cancel">取消</button><button class="primary" type="submit" id="at-save">加入动作库</button></div></form>`;
  const form = d.querySelector('#at-form');
  form.oninput = form.onchange = () => { readAtom(form); refreshAtom(form); };
  form.onsubmit = async e => { e.preventDefault(); await saveAtom(form); };
  d.querySelector('#at-cancel').onclick = () => d.close();
  refreshAtom(form);
}

function readAtom(form) {
  const v = n => form.elements[n]?.value ?? '';
  Object.assign(A.form, {name: v('name'), description: v('description'), subject: v('subject'), subjectName: v('subjectName'),
    mode: form.querySelector('[name="mode"]:checked')?.value, unit: v('unit'), by: v('by')});
}

function refreshAtom(form) {
  const library = A.ctx.library(), f = A.form;
  form.querySelector('[data-show="subjectName"]').hidden = Boolean(f.subject);
  const similar = similarAtoms(f.name, library.atoms);
  form.querySelector('#at-similar').innerHTML = similar.length
    ? `<p class="wz-warnings">动作库里有相近的：${similar.map(a => `<button type="button" class="link" data-use="${esc(a.id)}">${esc(a.name)}</button>`).join('、')}。如果就是它，点一下直接用。</p>` : '';
  form.querySelectorAll('[data-use]').forEach(b => { b.onclick = () => { dialog('atom-dialog').close(); A.done?.(b.dataset.use); }; });
  const errors = [...atomErrors(f, library), ...(String(f.by || '').trim() ? [] : ['请填写添加人'])];
  form.querySelector('#at-errors').innerHTML = (A.error ? [A.error] : []).concat(errors).map(m => `<li>${esc(m)}</li>`).join('');
  const subject = f.subject ? library.subjects[f.subject] : f.subjectName;
  form.querySelector('#at-preview').innerHTML = `<strong>＋ ${esc(f.name || '（动作名称）')}</strong><small>${esc(MODE_TEXT[f.mode] || '')} · 单位“${esc(f.unit)}” · ${esc(subject || '（对象）')}</small>`;
  form.querySelector('#at-save').disabled = errors.length > 0 || A.saving;
}

async function saveAtom(form) {
  readAtom(form);
  A.saving = true; A.error = ''; refreshAtom(form);
  try {
    const result = await A.ctx.newAtom({...A.form, subject: A.form.subject || null});
    remember.set('sop-confirm-by', A.form.by.trim());
    dialog('atom-dialog').close();
    A.done?.(result.id);
  } catch (error) {
    A.error = `未能加入：${error.message}`;
  }
  A.saving = false;
  if (dialog('atom-dialog').open) refreshAtom(form);
}
