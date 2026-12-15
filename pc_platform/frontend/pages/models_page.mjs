// Model registry page: scan training outputs, inspect training metadata and classes, and replace a model in the binding draft.
import {KIND_NAMES, bestMap, colorOf, defaultTrainedOn, metricRows, sizeText, slotFits, slotsUsing, usage} from '../models/models_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} }};
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

// ctx (from app.mjs): binding() is the editor's binding draft, published() its latest published version, apply(slot, spec, names) puts a model into it, goto(mode) switches page.
const S = {ctx: null, models: [], videos: [], path: null,
  slot: '', trainedOn: null, registerResult: null, registerError: '', registering: false};
let built = false;

export async function open(ctx) {
  S.ctx = ctx;
  if (!built) { build(); built = true; }
  await refresh();
}

function build() {
  $('models').innerHTML = `<div class="jobs-layout">
    <aside class="panel jobs-side"><div class="side-head"><h2>模型管理</h2><button id="model-refresh">刷新</button></div>
      <p class="micro">训练产生的权重都在这里。查看训练信息与类别，将选中的模型替换进工位绑定草稿；发布并下发后由 Orin 使用。</p><div id="model-list"></div></aside>
    <section class="job-view" id="model-view"></section></div>`;
  $('model-refresh').onclick = refresh;
  $('model-list').onclick = e => { const item = e.target.closest('[data-model]'); if (item) select(item.dataset.model); };
  $('model-list').onkeydown = e => { if (e.key === 'Enter') e.target.closest('[data-model]')?.click(); };
  const view = $('model-view');
  view.onclick = e => {
    if (e.target.closest('#model-register')) register();
    const go = e.target.closest('[data-goto]');
    if (go) S.ctx.goto(go.dataset.goto);
  };
  view.onchange = e => {
    const el = e.target;
    if (el.id === 'register-slot') { S.slot = el.value; S.trainedOn = null; S.registerResult = null; S.registerError = ''; renderDetail(); }
    if (el.dataset.trained !== undefined) {
      S.trainedOn = [...view.querySelectorAll('[data-trained]:checked')].map(x => x.value);
    }
  };
}

async function refresh() {
  $('model-list').innerHTML = '<div class="empty">正在读取模型…</div>';
  try {
    const data = await api('/api/models');
    S.models = data.models; S.videos = data.videos;
  } catch (error) {
    $('model-list').innerHTML = `<div class="empty">未能读取模型：${esc(error.message)}</div>`;
    return;
  }
  if (!S.models.some(m => m.path === S.path)) S.path = S.models[0]?.path || null;
  renderList();
  if (S.path) renderDetail(); else $('model-view').innerHTML = '<div class="empty"><strong>还没有模型</strong><span>在“模型训练”里训练一个。</span></div>';
}

function select(path) {
  if (path === S.path) return;
  Object.assign(S, {path, slot: '', trainedOn: null, registerResult: null, registerError: ''});
  renderList(); renderDetail();
}

const current = () => S.models.find(m => m.path === S.path);
const inUse = m => m.usedBy.some(u => u.latest);

function renderList() {
  const draft = S.ctx.binding(), published = S.ctx.published();
  const item = m => {
    const map = bestMap(m.training);
    const where = usage(m, published, draft).join('、');
    return `<article class="run-item ${m.path === S.path ? 'selected' : ''}" data-model="${esc(m.path)}" tabindex="0">
      <span class="dotline"><span class="state ${inUse(m) ? 'green' : 'gray'}">${esc(KIND_NAMES[m.kind] || '未知')}</span><strong>${esc(m.name)}</strong></span>
      <small>${esc((m.training.trainedAt || m.modified || '').replace('T', ' '))}${map !== undefined ? ` · mAP50-95 ${map.toFixed(3)}` : ''}${where ? ` · ${esc(where)}` : ''}${m.exists ? '' : ' · 文件不存在'}</small></article>`;
  };
  const used = S.models.filter(inUse), rest = S.models.filter(m => !inUse(m));
  $('model-list').innerHTML = (used.length ? `<h3 class="list-group">工位绑定在用</h3>${used.map(item).join('')}` : '') +
    (rest.length ? `<h3 class="list-group">其他训练输出</h3>${rest.map(item).join('')}` : '');
}

function renderDetail() {
  const m = current();
  if (!m) return;
  const t = m.training || {};
  const draft = S.ctx.binding();
  const metrics = metricRows(t);
  const used = m.usedBy.map(u => `<li>${esc(u.binding)} v${esc(u.version)} · ${esc(u.slot)}${u.latest ? ' <span class="tag blue">最新版本</span>' : ''}</li>`).join('');
  const live = slotsUsing(S.ctx.published(), m), draftOnly = slotsUsing(draft, m).filter(s => !live.includes(s));
  $('model-view').innerHTML = `<header class="run-head"><div><h2>${esc(m.name)}</h2>
      <small>${esc(KIND_NAMES[m.kind] || '类型未知')} · <code>${esc(m.path)}</code>${m.sha256 ? ` · ${esc(m.sha256.slice(0, 12))}…` : ''}${m.sizeBytes ? ` · ${sizeText(m.sizeBytes)}` : ''}${m.job ? ` · 训练任务 ${esc(m.job)}` : ''}</small></div></header>
    <div class="job-body">
      <section class="panel job-progress">
        <h3>训练</h3>
        ${t.task ? `<dl class="job-params"><dt>数据集</dt><dd>${esc(t.dataset || '')}${t.datasetMissing ? '（已不存在）' : ''}</dd>
          <dt>轮数</dt><dd>${esc(t.metrics?.epochs ?? '?')} / ${esc(t.epochs)}</dd><dt>输入尺寸</dt><dd>${esc(t.imgsz)}</dd>
          <dt>训练时间</dt><dd>${esc((t.trainedAt || '').replace('T', ' '))}</dd>
          ${t.keypoints ? `<dt>关键点</dt><dd>${esc(t.keypoints[0])} 个</dd>` : ''}</dl>
          ${t.classes ? `<div class="chips">${t.classes.map((c, i) => `<span class="tag" style="border-color:${colorOf(i)}">${esc(c)}</span>`).join('')}</div>` : ''}
          ${t.validationNote ? `<p class="${t.validation === 'replay' ? 'form-error' : 'micro'}">${esc(t.validationNote)}</p>` : ''}
          ${metrics.length ? `<table class="metric-table"><caption>最好的一轮（第 ${esc(t.metrics.best.epoch)} 轮）</caption><tbody>${metrics.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v.toFixed(3)}</td></tr>`).join('')}</tbody></table>
            <p class="micro">验证集来自同一批录像，这些数字只是开发诊断，不代表在新录像上的准确率。</p>` : ''}`
          : '<p class="micro">没有找到训练记录（不是由本项目的训练脚本生成，或记录已删除）。</p>'}
        <h3>用在哪里</h3>
        ${used ? `<ul class="job-results">${used}</ul>` : '<p class="micro">没有被已发布的工位绑定使用。</p>'}
        ${draftOnly.length ? `<p class="job-result">当前草稿（${esc(draft.id)}）的 ${esc(draftOnly.join('、'))} 换成了它，发布并下发后生效。</p>` : ''}
        ${registerSection(m, draft)}
      </section>
    </div>`;
}

function registerSection(m, draft) {
  if (!m.exists || !(m.kind in KIND_NAMES)) return '';
  const fits = slotFits(draft, m);
  if (!S.slot || !fits.some(f => f.slot === S.slot && f.ok)) S.slot = fits.find(f => f.ok)?.slot || '';
  const trained = S.trainedOn ?? defaultTrainedOn(draft, S.slot, S.videos);
  const result = S.registerResult;
  return `<h3>放进工位绑定草稿</h3>
    <p class="micro">替换 <b>${esc(draft.id)}</b>（当前工艺的工位绑定）里的一个模型位置，只改草稿；检查无误后发布新版本，再下发 Orin 生效。</p>
    ${fits.length ? `<label>模型位置<select id="register-slot">${fits.map(f => `<option value="${esc(f.slot)}" ${f.slot === S.slot ? 'selected' : ''} ${f.ok ? '' : 'disabled'}>${esc(f.slot)}${f.ok ? `（现为 ${esc(draft.models[f.slot].weights.split('/').slice(-4, -3)[0] || draft.models[f.slot].weights)}）` : `：${esc(f.reason)}`}</option>`).join('')}</select></label>` : '<p class="micro">这个工位绑定没有可替换的模型位置。</p>'}
    ${S.slot ? `<fieldset class="trained-on"><legend>训练画面来自哪些录像</legend>
        ${S.videos.map(v => `<label class="check"><input type="checkbox" data-trained value="${esc(v.sha256)}" ${trained.includes(v.sha256) ? 'checked' : ''}>${esc(v.name)} <small>${esc(v.source)}</small></label>`).join('') || '<p class="micro">没有登记的录像。</p>'}
        <small>训练来源会随模型记录，用于区分训练数据与后续独立验证数据。默认沿用被替换模型的记录。</small></fieldset>
      <label>操作人<input id="register-by" value="${esc(remember.get('sop-confirm-by'))}"></label>
      <button class="primary" id="model-register" ${S.registering ? 'disabled' : ''}>${S.registering ? '检查中…' : `放进草稿替换 ${esc(S.slot)}`}</button>` : ''}
    ${S.registerError ? `<p class="form-error" role="alert">${esc(S.registerError)}</p>` : ''}
    ${result ? `<div class="job-result">已放进草稿：${esc(result.slot)} 现在用 ${esc(m.name)}。</div>
      <ul class="warn-list">${result.warnings.map(w => `<li>${esc(w)}</li>`).join('')}</ul>
      <p><button data-goto="objects">去“对象与工位”检查类别映射</button> <button data-goto="editor">去发布</button></p>` : ''}`;
}

async function register() {
  const m = current(), draft = S.ctx.binding();
  const by = $('register-by')?.value.trim() || '';
  if (!by) { S.registerError = '请填写操作人'; renderDetail(); return; }
  remember.set('sop-confirm-by', by);
  const trainedOn = S.trainedOn ?? defaultTrainedOn(draft, S.slot, S.videos);
  S.registering = true; S.registerError = ''; renderDetail();
  try {
    const result = await api('/api/models/registration', {binding: draft, slot: S.slot, weights: m.path, trainedOnVideos: trainedOn, by});
    S.ctx.apply(result.slot, result.spec, result.names);
    S.registerResult = result;
  } catch (error) {
    S.registerError = `未能放进草稿：${error.message}`;
  }
  S.registering = false;
  renderList(); renderDetail();
}
