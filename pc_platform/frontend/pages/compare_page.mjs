// Regression comparison page: the published configs vs a candidate (the draft, or other versions) on the regression set.
import {PURPOSE, RESULT, caseTags, cell, changeText, frameRows, observationDiffs, pct, runProgress} from '../models/compare_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} }};
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}
const sec = t => `${Number(t).toFixed(1)}`;

// ctx (from app.mjs): recipe() the recipe in the top bar, flush() saves pending draft edits, openRun(id) shows a run.
const S = {ctx: null, list: [], id: null, result: null, poll: 0, onlyChanged: true, starting: false, error: '', catalog: null};
let built = false;

export async function open(ctx) {
  S.ctx = ctx;
  if (!built) { build(); built = true; }
  await refresh();
}

function build() {
  $('compare').innerHTML = `<div class="jobs-layout">
    <aside class="panel jobs-side"><div class="side-head"><h2>回归对比</h2></div>
      <p class="micro">发布前，用已发布版本和候选配置在固定回归集上各跑一遍，逐项看结论、识别片段和每帧条件变了什么。只说明变化，不说明哪边对。</p>
      <label class="cmp-by">发起人<input id="cmp-by" value="${esc(remember.get('sop-confirm-by'))}"></label>
      <div class="compare-actions"><button class="primary" id="cmp-draft">＋ 对比当前草稿</button><button id="cmp-versions">对比已发布版本…</button></div>
      <p class="form-error" id="cmp-error" role="alert"></p>
      <div id="cmp-list"></div></aside>
    <section class="job-view" id="cmp-view"></section></div>
    <dialog id="cmp-dialog" class="dialog"><form id="cmp-form" class="run-form"></form></dialog>`;
  $('cmp-draft').onclick = () => start('draft');
  $('cmp-versions').onclick = openVersions;
  $('cmp-list').onclick = e => { const item = e.target.closest('[data-reg]'); if (item) select(item.dataset.reg); };
  $('cmp-list').onkeydown = e => { if (e.key === 'Enter') e.target.closest('[data-reg]')?.click(); };
  $('cmp-view').onclick = e => {
    const run = e.target.closest('[data-open-run]');
    if (run) S.ctx.openRun(run.dataset.openRun);
    if (e.target.closest('#cmp-only')) { S.onlyChanged = e.target.checked; renderDetail(); }
  };
}

async function refresh() {
  S.list = (await api('/api/regressions')).filter(r => r.recipeId === S.ctx.recipe());
  if (!S.list.some(r => r.id === S.id)) S.id = S.list[0]?.id || null;
  renderList();
  if (S.id) await loadDetail(); else renderEmpty();
}

function renderList() {
  $('cmp-list').innerHTML = S.list.length ? S.list.map(r => `<article class="run-item ${r.id === S.id ? 'selected' : ''}" data-reg="${esc(r.id)}" tabindex="0">
      <span class="dotline"><span class="state ${r.finished ? 'green' : 'blue'}">${r.finished ? '完成' : '进行中'}</span><strong>${esc(r.candidate.label)}</strong></span>
      <small>对比 ${esc(r.baseline.label)}</small>
      <small>${esc(r.createdAt.replace('T', ' '))} · ${esc(r.by)} · ${esc(r.summary)}</small></article>`).join('')
    : '<div class="empty">当前工艺还没有回归对比。<br>改了配置之后，点“＋ 对比当前草稿”。</div>';
}

function renderEmpty() {
  $('cmp-view').innerHTML = `<div class="empty"><strong>回归对比</strong><span>在“工序编排”或“对象与工位”里改了配置（或在“模型”页换了模型）后，先在这里对比，再发布。草稿会以“影子运行”跑一遍，不算正式结果，也不能人工确认。</span></div>`;
}

async function select(id) { S.id = id; renderList(); await loadDetail(); }

async function loadDetail() {
  clearTimeout(S.poll);
  try { S.result = await api(`/api/regressions/${S.id}`); } catch (error) { S.result = null; $('cmp-view').innerHTML = `<div class="empty">${esc(error.message)}</div>`; return; }
  renderDetail();
  if (!S.result.finished && !$('compare').hidden) S.poll = setTimeout(async () => { await loadDetail(); if (S.result?.finished) await refreshList(); }, 2000);
}

async function refreshList() { S.list = (await api('/api/regressions')).filter(r => r.recipeId === S.ctx.recipe()); renderList(); }

async function start(candidate) {
  if (S.starting) return;
  const by = $('cmp-by').value.trim();
  if (!by) {
    $('cmp-error').textContent = '请先填写发起人';
    if ($('cmp-dialog').open) $('cmp-form-error').textContent = '请先在左侧填写发起人';
    return;
  }
  remember.set('sop-confirm-by', by);
  S.starting = true; $('cmp-error').textContent = '';
  try {
    if (candidate === 'draft') await S.ctx.flush();
    const record = await api('/api/regressions', {recipeId: S.ctx.recipe(), candidate, by});
    S.id = record.id;
    $('cmp-dialog').open && $('cmp-dialog').close();
    await refresh();
  } catch (error) {
    $('cmp-error').textContent = `未能开始对比：${error.message}`;
    if ($('cmp-dialog').open) $('cmp-form-error').textContent = error.message;
  }
  S.starting = false;
}

async function openVersions() {
  S.catalog = await api('/api/configs');
  const recipe = S.catalog.recipes.find(r => r.id === S.ctx.recipe());
  const bindings = S.catalog.bindings.filter(b => b.recipeId === S.ctx.recipe());
  const options = (versions, latest) => [...versions].reverse().map(v => `<option value="${v}">v${v}${v === latest ? '（已发布最新）' : ''}</option>`).join('');
  $('cmp-form').innerHTML = `<h2>对比已发布版本</h2>
    <p class="secondary">基准固定为已发布的最新版本；选另一组版本作候选，例如看上一个版本和现在比有什么不同。</p>
    <label>工艺版本<select id="cmp-rv">${options(recipe?.versions || [], recipe?.versions.at(-1))}</select></label>
    ${bindings.map(b => `<label>工位绑定 ${esc(b.id)}<select id="cmp-bv">${options(b.versions, b.versions.at(-1))}</select></label>`).join('')}
    <p class="form-error" id="cmp-form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" id="cmp-cancel">取消</button><button class="primary" type="submit">开始对比</button></div>`;
  $('cmp-cancel').onclick = () => $('cmp-dialog').close();
  $('cmp-form').onsubmit = e => { e.preventDefault(); start({recipeVersion: Number($('cmp-rv').value), bindingVersion: Number($('cmp-bv').value)}); };
  $('cmp-dialog').showModal();
}

function nodeTable(comparison) {
  const rows = comparison.nodes.filter(n => !S.onlyChanged || n.change);
  if (!rows.length) return '<p class="micro">所有检查项的状态和完成时刻都一致。</p>';
  return `<table class="metric-table cmp-table"><thead><tr><th>检查项</th><th>基准</th><th>候选</th><th>变化</th></tr></thead><tbody>
    ${rows.map(n => `<tr class="${n.change ? `chg ${esc(n.direction || n.change)}` : ''}"><th>${esc(n.name)}${n.target ? ` · ${esc(n.target)}` : ''}</th>
      <td>${esc(cell(n.a))}</td><td>${esc(cell(n.b))}</td><td>${esc(changeText(n))}</td></tr>`).join('')}</tbody></table>`;
}

function observationList(comparison, names) {
  const diffs = observationDiffs(comparison.observations);
  if (!diffs.length) return '<p class="micro">两边识别出的片段一一对应，起止时间差都在 0.5 秒内。</p>';
  const span = o => `${sec(o.start_s)}～${sec(o.end_s)} 秒${o.target ? `（${esc(o.target)}）` : ''}`;
  return `<ul class="cmp-obs">${diffs.map(d => `<li><b>${esc(names[d.check] || d.check)}</b>：基准 ${d.countA} 段，候选 ${d.countB} 段
      ${d.onlyA.length ? `<br><span class="only-a">只有基准有：${d.onlyA.map(span).join('；')}</span>` : ''}
      ${d.onlyB.length ? `<br><span class="only-b">只有候选有：${d.onlyB.map(span).join('；')}</span>` : ''}
      ${d.moved.length ? `<br>起止移动超过 0.5 秒：${d.moved.map(m => `${esc(m.a)} 开始 ${m.startShift_s > 0 ? '+' : ''}${m.startShift_s} 秒、结束 ${m.endShift_s > 0 ? '+' : ''}${m.endShift_s} 秒`).join('；')}` : ''}</li>`).join('')}</ul>`;
}

function frameTable(comparison, names) {
  const rows = frameRows(comparison.frames).filter(f => !S.onlyChanged || f.changed);
  if (!comparison.frames) return '<p class="micro">有一边是在保存逐帧条件之前跑的运行，没有逐帧对比。</p>';
  if (!rows.length) return '<p class="micro">每一帧的识别条件都完全一致。</p>';
  return `<table class="metric-table cmp-table"><thead><tr><th>检查项</th><th title="两边都能判断的帧里，结果相同的比例">可判断帧一致</th><th>全部帧一致</th>
      <th>真→假</th><th>假→真</th><th>变为未知</th><th>变为可判断</th></tr></thead><tbody>
    ${rows.map(f => f.onlyIn ? `<tr class="chg"><th>${esc(names[f.check] || f.check)}</th><td colspan="6">只有${f.onlyIn === 'a' ? '基准' : '候选'}有这个识别配置</td></tr>`
      : `<tr class="${f.changed ? 'chg' : ''}"><th>${esc(names[f.check] || f.check)}</th><td>${pct(f.knownAgreement)}</td><td>${pct(f.agreement)}</td>
        <td>${f.trueToFalse || ''}</td><td>${f.falseToTrue || ''}</td><td>${f.becameUnknown || ''}</td><td>${f.becameKnown || ''}</td></tr>`).join('')}</tbody></table>
    <p class="micro">共 ${rows[0]?.frames ?? 0} 帧。“可判断帧一致”只看两边都判断得出的帧，即行为级一致率；判断不出（未知）的变化单独计数。</p>`;
}

function caseSection(item) {
  const c = item.case;
  const head = `<h3>${esc(c.id)} <small>${sec(c.start_s)}～${sec(c.end_s)} 秒${c.note ? ` · ${esc(c.note)}` : ''}</small></h3>`;
  if (!item.comparison) {
    const p = runProgress(item.status);
    return `<section class="panel cmp-case">${head}
      <p>基准运行 ${esc(item.baselineRun)}${item.reused[0] ? '（复用已有运行）' : ''}：${esc(p.a)}</p>
      <p>候选运行 ${esc(item.candidateRun)}${item.reused[1] ? '（复用已有运行）' : ''}：${esc(p.b)}</p>
      ${item.missing ? '<p class="form-error">有运行记录已删除，无法继续对比。</p>'
        : item.failed ? '<p class="form-error">有运行失败，可在“运行与回放”里查看原因并重试。</p>'
        : '<p class="micro">画面信息有缓存时只需识别和判定，几秒到几十秒；换了模型要重新提取画面信息，需要几分钟。</p>'}</section>`;
  }
  const cmp = item.comparison;
  const names = Object.fromEntries(cmp.nodes.map(n => [n.check, n.name]));
  const purpose = cmp.video.purpose;
  return `<section class="panel cmp-case">${head}
    <div class="cmp-tags">${caseTags(cmp.summary).map(t => `<span class="tag ${t.tone}">${esc(t.text)}</span>`).join('')}</div>
    ${purpose !== 'test' ? `<p class="micro warn-text">录像用途：${esc(PURPOSE[purpose] || '未标')}。变化只说明改动的影响，不代表准确率。</p>` : ''}
    ${cmp.windowsDiffer ? '<p class="micro">两次运行时间段不同，只比较重叠部分。</p>' : ''}
    <div class="cmp-verdict"><div><small>基准 · ${esc(cmp.a.label)}</small><strong>${esc(RESULT[cmp.a.status] || cmp.a.status)}</strong><button data-open-run="${esc(cmp.a.run)}">打开运行</button></div>
      <span aria-hidden="true">→</span>
      <div><small>候选 · ${esc(cmp.b.label)}</small><strong>${esc(RESULT[cmp.b.status] || cmp.b.status)}</strong><button data-open-run="${esc(cmp.b.run)}">打开运行</button></div></div>
    <h4>检查项结论</h4>${nodeTable(cmp)}
    <h4>识别片段</h4>${observationList(cmp, names)}
    <h4>逐帧识别条件</h4>${frameTable(cmp, names)}
    ${cmp.issues.added.length || cmp.issues.removed.length ? `<h4>问题清单</h4><ul class="cmp-obs">
      ${cmp.issues.added.map(i => `<li class="only-b">候选新增：${esc(i.message)}</li>`).join('')}
      ${cmp.issues.removed.map(i => `<li class="only-a">候选不再有：${esc(i.message)}</li>`).join('')}</ul>` : ''}
  </section>`;
}

function renderDetail() {
  const r = S.result;
  if (!r) return;
  $('cmp-view').innerHTML = `<header class="run-head"><div><h2>${esc(r.candidate.label)}</h2>
      <small>基准：${esc(r.baseline.label)} · ${esc(r.id)} · 发起人 ${esc(r.by)} · ${esc(r.createdAt.replace('T', ' '))}</small></div>
      <label class="check"><input type="checkbox" id="cmp-only" ${S.onlyChanged ? 'checked' : ''}> 只看有变化的</label></header>
    <div class="cmp-body">${r.cases.map(caseSection).join('')}</div>`;
}
