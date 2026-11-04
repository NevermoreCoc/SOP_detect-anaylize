// Background jobs page: queue training and benchmarks, follow progress and logs, cancel. The service runs them.
import {ACTIVE, STATES, curves, defaults, duration, polyline} from './jobs_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} }};
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

const S = {jobs: [], kinds: null, id: null, detail: null, poll: 0, form: null, logAtBottom: true};
let built = false;

export async function open() {
  if (!built) { build(); built = true; }
  S.kinds = await api('/api/jobs/kinds');
  await refresh();
}

function build() {
  $('jobs').innerHTML = `<div class="jobs-layout">
    <aside class="panel jobs-side"><div class="side-head"><h2>后台任务</h2><button class="primary" id="job-new">＋ 新建任务</button></div>
      <p class="micro">任务一个接一个在本机后台执行，可以关掉页面；与录像运行同时进行会互相拖慢。</p><div id="job-list"></div></aside>
    <section class="job-view" id="job-view"></section></div>
    <dialog id="job-dialog" class="dialog"><form id="job-form" class="run-form"></form></dialog>`;
  $('job-new').onclick = openForm;
  $('job-list').onclick = e => { const item = e.target.closest('[data-job]'); if (item) select(item.dataset.job); };
  $('job-list').onkeydown = e => { if (e.key === 'Enter') e.target.closest('[data-job]')?.click(); };
  $('job-view').onclick = async e => {
    if (e.target.closest('[data-cancel]')) {
      if (!window.confirm('确定取消这个任务？已产生的输出会保留，但可能不完整。')) return;
      try { await api(`/api/jobs/${S.id}/cancel`, {}); } catch (error) { window.alert(`未能取消：${error.message}`); }
      await refresh();
    }
  };
}

async function refresh() {
  S.jobs = await api('/api/jobs');
  if (!S.id && S.jobs.length) S.id = S.jobs[0].id;
  renderList();
  if (S.id) await loadDetail(); else renderEmpty();
  clearTimeout(S.poll);
  if (S.jobs.some(j => ACTIVE.includes(j.state)) && !$('jobs').hidden) S.poll = setTimeout(refresh, 1500);
}

async function select(id) { S.id = id; S.logAtBottom = true; renderList(); await loadDetail(); }

function renderList() {
  $('job-list').innerHTML = S.jobs.length ? S.jobs.map(j => {
    const [name, tone] = STATES[j.state] || [j.state, 'gray'];
    return `<article class="run-item ${j.id === S.id ? 'selected' : ''}" data-job="${esc(j.id)}" tabindex="0">
      <span class="dotline"><span class="state ${tone}">${esc(name)}</span><strong>${esc(j.title)}</strong></span>
      <small>${esc(j.createdAt.replace('T', ' '))} · ${esc(j.by)}${duration(j) ? ` · ${duration(j)}` : ''}</small></article>`;
  }).join('') : '<div class="empty">还没有任务。<br>点上方“＋ 新建任务”训练模型或测速。</div>';
}

function renderEmpty() {
  $('job-view').innerHTML = `<div class="empty"><strong>后台任务</strong><span>训练框检测或关键点模型、在本机测模型推理速度。任务在后台一个接一个执行，进度和日志都在这里。</span></div>`;
}

async function loadDetail() {
  const keepLog = $('job-log');
  if (keepLog) S.logAtBottom = keepLog.scrollTop + keepLog.clientHeight >= keepLog.scrollHeight - 8;
  try { S.detail = await api(`/api/jobs/${S.id}`); } catch { S.id = null; renderEmpty(); return; }
  renderDetail();
}

function chart(curve) {
  const w = 220, h = 56, last = curve.points.at(-1)[1];
  return `<figure class="curve"><figcaption>${esc(curve.label)} <b>${last.toFixed(3)}</b></figcaption>
    <svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" role="img" aria-label="${esc(curve.label)}随轮次变化"><polyline points="${polyline(curve.points, w, h, 4)}"/></svg></figure>`;
}

function renderDetail() {
  const {job, progress, log} = S.detail;
  const [name, tone] = STATES[job.state] || [job.state, 'gray'];
  const kind = S.kinds?.[job.kind];
  const label = (p, v) => kind?.params.find(x => x.name === p)?.choices?.find(c => c.value === v)?.label || v;
  const fraction = job.state === 'done' ? 1 : Math.min(Math.max(progress.fraction || 0, 0), 1);
  const found = curves(progress.history);
  const result = progress.result;
  $('job-view').innerHTML = `<header class="run-head"><div><h2>${esc(job.title)}</h2>
      <small>${esc(kind?.title || job.kind)} · ${esc(job.id)} · 发起人 ${esc(job.by)} · ${esc(job.createdAt.replace('T', ' '))}${duration(job) ? ` · 用时 ${duration(job)}` : ''}</small></div>
      <div class="job-state"><span class="state ${tone}">${esc(name)}</span>${ACTIVE.includes(job.state) ? '<button type="button" data-cancel>取消任务</button>' : ''}</div></header>
    <div class="job-body">
      <section class="panel job-progress"><h3>进度</h3>
        <progress max="1" value="${fraction}"></progress>
        <p>${esc(job.state === 'queued' ? '排队中，前面的任务完成后开始' : progress.message || progress.stage || (job.state === 'running' ? '启动中…' : ''))}</p>
        ${job.error ? `<p class="form-error">${esc(job.error)}</p>` : ''}
        ${result ? `<p class="job-result">平均 <b>${esc(result.msMean)}</b> 毫秒／帧 · <b>${esc(result.fps)}</b> 帧/秒 · P90 ${esc(result.msP90)} 毫秒 · 共 ${esc(result.frames)} 帧（本机 CPU，不含解码）</p>` : ''}
        ${found.length ? `<div class="curves">${found.map(chart).join('')}</div><p class="micro">共 ${progress.history.length} 轮${progress.final ? `；最终权重验证：${Object.entries(progress.final).map(([k, v]) => `${esc(k.replace('metrics/', ''))} ${v}`).join('，')}` : ''}；同一录像的数据集上的指标只是开发诊断，不代表准确率。</p>` : ''}
        <h3>参数</h3><dl class="job-params">${Object.entries(job.params).map(([p, v]) =>
          `<dt>${esc(kind?.params.find(x => x.name === p)?.label || p)}</dt><dd>${esc(label(p, v))}</dd>`).join('')}</dl>
        <h3>输出</h3><ul class="job-results">${Object.entries(job.results).map(([k, v]) => `<li>${esc(k)}：<code>${esc(v)}</code></li>`).join('')}</ul>
        <p class="micro">输出在 <code>${esc(job.output)}</code>（不入 git）。训练出的模型要在工位绑定里登记后，运行才会使用。</p>
      </section>
      <section class="panel job-log-panel"><h3>日志</h3><pre id="job-log">${esc(log || '（还没有输出）')}</pre></section>
    </div>`;
  const pre = $('job-log');
  if (S.logAtBottom) pre.scrollTop = pre.scrollHeight;
}

function openForm() {
  const names = Object.keys(S.kinds || {});
  if (!names.length) return;
  S.form = {kind: S.form?.kind && S.kinds[S.form.kind] ? S.form.kind : names[0]};
  S.form.params = defaults(S.kinds[S.form.kind]);
  renderForm();
  $('job-dialog').showModal();
}

function renderForm() {
  const kind = S.kinds[S.form.kind];
  const field = p => {
    const value = S.form.params[p.name];
    const input = p.type === 'int'
      ? `<input type="number" data-param="${esc(p.name)}" min="${p.min}" max="${p.max}" step="1" value="${esc(value)}" required>`
      : p.choices.length
        ? `<select data-param="${esc(p.name)}">${p.choices.map(c => `<option value="${esc(c.value)}" ${String(c.value) === String(value) ? 'selected' : ''}>${esc(c.label)}</option>`).join('')}</select>`
        : '<em class="micro">没有可选项</em>';
    return `<label>${esc(p.label)}${input}${p.help ? `<small>${esc(p.help)}</small>` : ''}</label>`;
  };
  const missing = kind.params.filter(p => p.type === 'choice' && !p.choices.length).map(p => p.label);
  $('job-form').innerHTML = `<h2>新建后台任务</h2>
    <label>任务<select id="job-kind">${Object.entries(S.kinds).map(([id, k]) => `<option value="${esc(id)}" ${id === S.form.kind ? 'selected' : ''}>${esc(k.title)}</option>`).join('')}</select></label>
    <p class="secondary">${esc(kind.note)}</p>
    ${kind.params.map(field).join('')}
    <label>发起人<input id="job-by" required value="${esc(remember.get('sop-confirm-by'))}"></label>
    ${missing.length ? `<p class="form-error">没有可选的${esc(missing.join('、'))}，暂时不能新建这种任务。</p>` : ''}
    <p id="job-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" id="job-cancel">取消</button><button class="primary" type="submit" ${missing.length ? 'disabled' : ''}>加入队列</button></div>`;
  $('job-kind').onchange = e => { S.form = {kind: e.target.value, params: defaults(S.kinds[e.target.value])}; renderForm(); };
  $('job-form').onchange = e => {
    const p = e.target.dataset.param; if (!p) return;
    const spec = kind.params.find(x => x.name === p);
    const choice = spec.choices?.find(c => String(c.value) === e.target.value);
    S.form.params[p] = spec.type === 'int' ? Number(e.target.value) : choice ? choice.value : e.target.value;
  };
  $('job-cancel').onclick = () => $('job-dialog').close();
  $('job-form').onsubmit = async e => {
    e.preventDefault();
    const by = $('job-by').value.trim(); remember.set('sop-confirm-by', by);
    try {
      const job = await api('/api/jobs', {kind: S.form.kind, params: S.form.params, by});
      $('job-dialog').close(); S.id = job.id; S.logAtBottom = true; await refresh();
    } catch (error) { $('job-error').textContent = `未能新建：${error.message}`; }
  };
}
