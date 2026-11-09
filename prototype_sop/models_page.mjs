// Model registry page: every trained model with what it was trained on, a one-frame trial run, and putting it into the binding draft.
import {KIND_NAMES, bestMap, boxes, classCounts, colorOf, comparable, defaultTrainedOn, metricRows, sizeText, slotFits, slotsUsing, usage} from './models_model.mjs';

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
const S = {ctx: null, models: [], videos: [], path: null, trial: null, trialBusy: false, trialError: '', compare: '', video: '', t: null,
  conf: 0.25, slot: '', trainedOn: null, registerResult: null, registerError: '', registering: false};
let built = false;

export async function open(ctx) {
  S.ctx = ctx;
  if (!built) { build(); built = true; }
  await refresh();
}

function build() {
  $('models').innerHTML = `<div class="jobs-layout">
    <aside class="panel jobs-side"><div class="side-head"><h2>模型</h2><button id="model-refresh">刷新</button></div>
      <p class="micro">训练产生的权重都在这里。放进工位绑定草稿并发布后，新的运行才会使用。</p><div id="model-list"></div></aside>
    <section class="job-view" id="model-view"></section></div>`;
  $('model-refresh').onclick = refresh;
  $('model-list').onclick = e => { const item = e.target.closest('[data-model]'); if (item) select(item.dataset.model); };
  $('model-list').onkeydown = e => { if (e.key === 'Enter') e.target.closest('[data-model]')?.click(); };
  const view = $('model-view');
  view.onclick = e => {
    if (e.target.closest('#trial-run')) runTrial();
    if (e.target.closest('#model-register')) register();
    const go = e.target.closest('[data-goto]');
    if (go) S.ctx.goto(go.dataset.goto);
  };
  view.oninput = e => {
    const el = e.target;
    if (el.id === 'trial-t' || el.id === 'trial-range') { S.t = el.value === '' ? null : Number(el.value); syncTime(el.id); }
  };
  view.onchange = e => {
    const el = e.target;
    if (el.id === 'trial-video') { S.video = el.value; S.trial = null; S.t = null; renderTrial(); }
    if (el.id === 'trial-compare') S.compare = el.value;
    if (el.id === 'trial-conf') S.conf = Number(el.value);
    if (el.id === 'register-slot') { S.slot = el.value; S.trainedOn = null; S.registerResult = null; S.registerError = ''; renderDetail(); }
    if (el.dataset.trained !== undefined) {
      S.trainedOn = [...view.querySelectorAll('[data-trained]:checked')].map(x => x.value);
    }
  };
  view.onkeydown = e => { if (e.key === 'Enter' && e.target.id === 'trial-t') { e.preventDefault(); runTrial(); } };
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
  if (!S.video && S.videos.length) S.video = S.videos[0].sha256;
  if (!S.models.some(m => m.path === S.path)) S.path = S.models[0]?.path || null;
  renderList();
  if (S.path) renderDetail(); else $('model-view').innerHTML = '<div class="empty"><strong>还没有模型</strong><span>在“后台任务”里训练一个。</span></div>';
}

function select(path) {
  if (path === S.path) return;
  Object.assign(S, {path, trial: null, trialError: '', compare: '', slot: '', trainedOn: null, registerResult: null, registerError: ''});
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
      <small>${esc(KIND_NAMES[m.kind] || '类型未知')} · <code>${esc(m.path)}</code>${m.sha256 ? ` · ${esc(m.sha256.slice(0, 12))}…` : ''}${m.sizeBytes ? ` · ${sizeText(m.sizeBytes)}` : ''}${m.job ? ` · 后台任务 ${esc(m.job)}` : ''}</small></div></header>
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
        ${draftOnly.length ? `<p class="job-result">当前草稿（${esc(draft.id)}）的 ${esc(draftOnly.join('、'))} 换成了它，发布后生效。</p>` : ''}
        ${registerSection(m, draft)}
      </section>
      <section class="panel job-progress" id="trial-panel"></section>
    </div>`;
  renderTrial();
}

function registerSection(m, draft) {
  if (!m.exists || !(m.kind in KIND_NAMES)) return '';
  const fits = slotFits(draft, m);
  if (!S.slot || !fits.some(f => f.slot === S.slot && f.ok)) S.slot = fits.find(f => f.ok)?.slot || '';
  const trained = S.trainedOn ?? defaultTrainedOn(draft, S.slot, S.videos);
  const result = S.registerResult;
  return `<h3>放进工位绑定草稿</h3>
    <p class="micro">替换 <b>${esc(draft.id)}</b>（当前工艺的工位绑定）里的一个模型位置，只改草稿；检查无误后在顶部“发布新版本…”才生效。</p>
    ${fits.length ? `<label>模型位置<select id="register-slot">${fits.map(f => `<option value="${esc(f.slot)}" ${f.slot === S.slot ? 'selected' : ''} ${f.ok ? '' : 'disabled'}>${esc(f.slot)}${f.ok ? `（现为 ${esc(draft.models[f.slot].weights.split('/').slice(-4, -3)[0] || draft.models[f.slot].weights)}）` : `：${esc(f.reason)}`}</option>`).join('')}</select></label>` : '<p class="micro">这个工位绑定没有可替换的模型位置。</p>'}
    ${S.slot ? `<fieldset class="trained-on"><legend>训练画面来自哪些录像</legend>
        ${S.videos.map(v => `<label class="check"><input type="checkbox" data-trained value="${esc(v.sha256)}" ${trained.includes(v.sha256) ? 'checked' : ''}>${esc(v.name)} <small>${esc(v.source)}</small></label>`).join('') || '<p class="micro">没有登记的录像。</p>'}
        <small>选中的录像以后只能做“训练回看”，不能当验收录像。默认沿用被替换模型的记录。</small></fieldset>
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

function syncTime(source) {
  const other = $(source === 'trial-t' ? 'trial-range' : 'trial-t');
  if (other && S.t !== null) other.value = S.t;
}

function figure(result, trial) {
  const found = boxes(result.detections, trial.width, trial.height);
  const shapes = found.map(d => `<g style="--c:${colorOf(d.cls)}"><rect x="${d.x}" y="${d.y}" width="${d.w}" height="${d.h}"/>
      <text x="${d.x + d.w / 2 > trial.width / 2 ? d.x + d.w - 2 : d.x + 2}" y="${Math.max(d.y - 3, 10)}" text-anchor="${d.x + d.w / 2 > trial.width / 2 ? 'end' : 'start'}">${esc(d.name)} ${d.conf.toFixed(2)}</text>
      ${d.points.map((p, i) => `<circle cx="${p.x}" cy="${p.y}" r="${i === 0 ? 5 : 3.5}" class="${p.c !== null && p.c < 0.5 ? 'low' : ''}"/>`).join('')}</g>`).join('');
  return `<figure class="trial-figure"><div class="trial-frame"><img src="${trial.frame}" alt="第 ${trial.t} 秒的画面">
      <svg viewBox="0 0 ${trial.width} ${trial.height}" style="font-size:${Math.round(trial.width / 18)}px" aria-hidden="true">${shapes}</svg></div>
    <figcaption><b>${esc(result.name)}</b> · ${found.length} 个框 · ${esc(result.ms)} 毫秒 · 输入 ${esc(result.imgsz)}</figcaption></figure>`;
}

function renderTrial() {
  const panel = $('trial-panel');
  if (!panel) return;
  const m = current();
  if (!m?.exists) { panel.innerHTML = '<h3>试跑</h3><p class="micro">权重文件不存在，不能试跑。</p>'; return; }
  const draft = S.ctx.binding();
  const others = comparable(S.models, m, draft);
  if (S.compare && !others.some(o => o.path === S.compare)) S.compare = '';
  // A model not in use is compared with the one it would replace, unless the person chose otherwise.
  if (S.compare === '' && !S.trial && !slotsUsing(draft, m).length && others[0] && slotFits(draft, m).some(f => f.ok && draft.models[f.slot].weights === others[0].path)) S.compare = others[0].path;
  const trial = S.trial;
  const duration = trial?.duration;
  const counts = trial ? classCounts(trial.results) : [];
  const two = trial?.results.length === 2;
  panel.innerHTML = `<h3>试跑</h3>
    <p class="micro">在一帧画面上看模型找到了什么；可与另一个同类模型并排对比。只看一帧，不代表整段录像的效果。</p>
    <div class="trial-controls">
      <label>录像<select id="trial-video">${S.videos.map(v => `<option value="${esc(v.sha256)}" ${v.sha256 === S.video ? 'selected' : ''}>${esc(v.name)}</option>`).join('')}</select></label>
      <label>时刻（秒）<input id="trial-t" type="number" min="0" step="0.5" ${duration ? `max="${duration}"` : ''} value="${S.t ?? ''}" placeholder="中间"></label>
      <label>置信度阈值<input id="trial-conf" type="number" min="0.01" max="0.95" step="0.05" value="${S.conf}"></label>
      <label>对比<select id="trial-compare"><option value="">不对比</option>${others.map(o => `<option value="${esc(o.path)}" ${o.path === S.compare ? 'selected' : ''}>${esc(o.name)}${inUse(o) ? '（在用）' : ''}</option>`).join('')}</select></label>
      <button class="primary" id="trial-run" ${S.trialBusy || !S.videos.length ? 'disabled' : ''}>${S.trialBusy ? '试跑中…' : '试跑'}</button>
    </div>
    ${duration ? `<input id="trial-range" class="trial-range" type="range" min="0" max="${duration}" step="0.5" value="${S.t ?? trial.t}" aria-label="时刻">` : ''}
    ${S.trialBusy && !trial ? '<p class="micro">首次加载模型要几秒钟。</p>' : ''}
    ${S.trialError ? `<p class="form-error" role="alert">${esc(S.trialError)}</p>` : ''}
    ${trial ? `<p class="micro">第 ${esc(trial.t)} 秒 / 共 ${esc(trial.duration)} 秒</p>
      <div class="trial-grid">${trial.results.map(r => figure(r, trial)).join('')}</div>
      ${counts.length ? `<table class="metric-table trial-counts"><thead><tr><th>类别</th>${trial.results.map(r => `<th>${esc(r.name)}</th>`).join('')}</tr></thead>
        <tbody>${counts.map(c => `<tr class="${two && c.counts[0] !== c.counts[1] ? 'differs' : ''}"><th>${esc(c.name)}</th>${c.counts.map(n => `<td>${n}</td>`).join('')}</tr>`).join('')}</tbody></table>
        ${two ? '<p class="micro">两个模型数量不同的类别标为橙色。</p>' : ''}` : '<p class="micro">这一帧没有找到任何物体。</p>'}` : ''}`;
}

async function runTrial() {
  const m = current();
  if (!m || S.trialBusy) return;
  S.trialBusy = true; S.trialError = ''; renderTrial();
  try {
    S.trial = await api('/api/models/trial', {weights: [m.path, ...(S.compare ? [S.compare] : [])], video: S.video, t: S.t, conf: S.conf});
    S.t = S.trial.t;
  } catch (error) {
    S.trialError = `试跑失败：${error.message}`;
  }
  S.trialBusy = false;
  if (current() === m) renderTrial();
}
