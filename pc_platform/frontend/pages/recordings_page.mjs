// 录像收件箱：从 Orin 按轮结果拉回录像段，指定训练／调参／测试用途后登记，再按某一轮建运行去回放和标真值。
// 录像在 Orin 上按工位“录像”设置录制（工位页的录像卡）；这里只拉取、登记、建运行，不改原片。
import {formatBytes, formatWindow, localToIso, PURPOSE_LABELS, RESULT_LABELS, summarize} from '../models/recording_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} }};

const S = {stations: [], station: null, settings: null, inbox: [], orin: null, orinError: null, busy: false,
  message: '', failed: false, purposes: {}, openRun: null};

async function api(path, body, method) {
  const verb = method || (body === undefined ? 'GET' : 'POST');
  const response = await fetch(path, verb === 'GET' ? {} : {method: verb, headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

export async function open(options = {}) {
  S.openRun = options.openRun || null;
  if (!$('recordings').dataset.built) { build(); $('recordings').dataset.built = '1'; }
  try {
    S.stations = (await api('/api/stations')).stations || [];
    S.settings = await api('/api/recordings/settings');
  } catch (error) {
    $('rec-body').innerHTML = `<p class="push-error">读取失败：${esc(error.message)}</p>`;
    return;
  }
  if (!S.stations.some(s => s.id === S.station)) S.station = S.stations[0]?.id || null;
  paintForm();
  await load();
}

function build() {
  $('recordings').innerHTML = `<div class="stations-page recordings-page">
    <section class="panel station-push-head">
      <div class="push-intro"><h2>录像收件箱</h2>
        <p class="muted">Orin 识别的同时录像；这里按每轮的结果把值得标的录像段拉回 PC，指定用途后登记，再为某一轮建运行，
          到“运行与回放”里看证据、修真值，用于再训练和验收。</p></div>
      <label>工位<select id="rec-station"></select></label>
      <label>登记人<input id="rec-by" value="${esc(remember.get('push-operator'))}" placeholder="填写登记人" autocomplete="off"></label>
    </section>
    <section class="panel detail-card">
      <h3>从 Orin 拉取</h3>
      <p class="muted" id="rec-orin"></p>
      <div class="form-row">
        <label>从<input type="datetime-local" id="rec-since"></label>
        <label>到<input type="datetime-local" id="rec-until"></label>
        <label class="check"><input type="checkbox" id="rec-ng"> 不合格全要</label>
        <label class="check"><input type="checkbox" id="rec-review"> 待复核全要</label>
        <label>合格轮抽取比例<input id="rec-ok" inputmode="decimal" autocomplete="off"></label>
        <label>每轮前后多留（秒）<input id="rec-margin" inputmode="decimal" autocomplete="off"></label>
        <button class="primary" id="rec-pull">拉取</button>
        <button id="rec-refresh">刷新</button>
      </div>
      <p class="muted">时间留空表示 Orin 上现有的全部轮。只下载覆盖选中轮的录像段，已在收件箱的段不重复下载，断了再点一次会续传。</p>
      <p id="rec-message"></p>
    </section>
    <section class="panel" id="rec-body"></section>
  </div>`;
  $('rec-station').onchange = async e => { S.station = e.target.value; S.message = ''; await load(); };
  $('rec-by').oninput = e => remember.set('push-operator', e.target.value.trim());
  $('rec-pull').onclick = pull;
  $('rec-refresh').onclick = load;
  $('rec-body').onclick = e => {
    const button = e.target.closest('[data-act]');
    if (!button) return;
    if (button.dataset.act === 'register') register(button.dataset.file);
    if (button.dataset.act === 'run') createRun(button.dataset.file, button.dataset.cycle);
  };
  $('rec-body').onchange = e => {
    if (e.target.dataset.purpose) S.purposes[e.target.dataset.purpose] = e.target.value;
  };
}

function paintForm() {
  $('rec-station').innerHTML = S.stations.map(s => `<option value="${esc(s.id)}" ${s.id === S.station ? 'selected' : ''}>
    ${esc(s.name)}（${esc(s.id)}）</option>`).join('') || '<option value="">没有工位</option>';
  const pull = S.settings?.pull || {results: ['ng', 'review'], okFraction: 0.1, marginS: 5};
  $('rec-ng').checked = pull.results.includes('ng');
  $('rec-review').checked = pull.results.includes('review');
  if (!$('rec-ok').value) $('rec-ok').value = pull.okFraction;
  if (!$('rec-margin').value) $('rec-margin').value = pull.marginS;
}

function paintMessage() {
  const el = $('rec-message');
  el.className = S.message ? (S.failed ? 'push-error' : 'push-done') : '';
  el.textContent = S.message;
}

async function load() {
  if (!S.station) { $('rec-body').innerHTML = '<p class="empty">没有工位。</p>'; return; }
  const station = S.stations.find(s => s.id === S.station);
  try {
    S.inbox = (await api(`/api/recordings/inbox?station=${encodeURIComponent(S.station)}`)).segments || [];
  } catch (error) {
    S.inbox = [];
    S.message = `收件箱读取失败：${error.message}`; S.failed = true;
  }
  S.orin = null; S.orinError = null;
  if (station?.edge) {
    try { S.orin = await api(`/api/recordings/orin?station=${encodeURIComponent(S.station)}`); }
    catch (error) { S.orinError = error.message; }
  }
  paintOrin(station);
  paintMessage();
  render();
}

function paintOrin(station) {
  const el = $('rec-orin');
  if (!station?.edge) { el.textContent = '这个工位还没有配置 Orin 地址（在“工位、工单与模型下发”里填）。'; return; }
  if (S.orinError) { el.textContent = `读不到 Orin 上的录像：${S.orinError}`; return; }
  const segments = S.orin?.segments || [];
  const bytes = segments.reduce((sum, s) => sum + (s.bytes || 0), 0);
  const when = text => String(text || '').slice(0, 16).replace('T', ' ');
  const range = segments.length ? `，${when(segments[0].start)} 至 ${when(segments.at(-1).end)}` : '';
  el.textContent = `${S.orin?.enabled ? 'Orin 正在按设置录像' : 'Orin 上这个工位没有开启录像（工位页的录像卡设置后下发换型）'}；` +
    `本机现有 ${segments.length} 段，共 ${formatBytes(bytes)}${range}`;
}

function cycleChip(segment, cycle) {
  const canRun = segment.registered && cycle.videoWindow;
  return `<span class="tag rec-${esc(cycle.result)}" title="${esc(cycle.id)} · ${esc(cycle.startedAt || '')}">
    ${esc(RESULT_LABELS[cycle.result] || cycle.result)} · ${esc(formatWindow(cycle.videoWindow))}
    ${canRun ? `<button class="link" data-act="run" data-file="${esc(segment.file)}" data-cycle="${esc(cycle.id)}"
      title="用这一轮在录像里的时间段建一次运行，接着回放与标真值">建运行</button>` : ''}</span>`;
}

function purposeCell(segment) {
  if (segment.registered) {
    return `<span class="station-state ok">${esc(PURPOSE_LABELS[segment.registered.purpose] || segment.registered.purpose)}</span>
      <span class="muted">${esc(segment.registered.by)} · ${esc(String(segment.registered.at || '').slice(0, 10))}</span>`;
  }
  const chosen = S.purposes[segment.file] || '';
  return `<select data-purpose="${esc(segment.file)}"><option value="">选择用途</option>${Object.entries(PURPOSE_LABELS).map(([id, label]) =>
    `<option value="${id}" ${id === chosen ? 'selected' : ''}>${label}</option>`).join('')}</select>
    <button data-act="register" data-file="${esc(segment.file)}" ${S.busy ? 'disabled' : ''}>登记</button>`;
}

function render() {
  const body = $('rec-body');
  if (!S.inbox.length) {
    body.innerHTML = '<p class="empty">收件箱是空的：在上面选好范围后点“拉取”。</p>';
    return;
  }
  const sum = summarize(S.inbox);
  const counts = Object.entries(sum.byResult).map(([k, n]) => `${RESULT_LABELS[k] || k} ${n}`).join(' · ');
  const rows = [...S.inbox].reverse().map(segment => `<tr>
      <td>${esc(String(segment.start || '').slice(0, 19).replace('T', ' '))}<br>
        <span class="muted">至 ${esc(String(segment.end || '').slice(11, 19))} · ${esc(formatBytes(segment.bytes))}</span></td>
      <td><div class="chips">${(segment.cycles || []).map(c => cycleChip(segment, c)).join('')}</div></td>
      <td>${purposeCell(segment)}</td></tr>`).join('');
  body.innerHTML = `<p class="muted">共 ${sum.segments} 段（未登记 ${sum.pending}），覆盖 ${sum.cycles} 轮：${esc(counts)}。
      “测试”用途的录像以后不能再用于训练，只有它能做验收。</p>
    <div class="table-wrap"><table class="rec-table"><thead><tr><th>录像段</th><th>覆盖的轮（录像内时间）</th><th>用途</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

async function busy(run) {
  S.busy = true; S.message = ''; paintMessage(); render();
  try {
    S.message = await run(); S.failed = false;
  } catch (error) {
    S.message = error.message; S.failed = true;
  }
  S.busy = false;
  await load();
}

async function pull() {
  const results = [['rec-ng', 'ng'], ['rec-review', 'review']].filter(([id]) => $(id).checked).map(([, r]) => r);
  const okFraction = Number($('rec-ok').value);
  const marginS = Number($('rec-margin').value);
  if (!(okFraction >= 0 && okFraction <= 1)) { S.message = '合格轮抽取比例要在 0 到 1 之间'; S.failed = true; paintMessage(); return; }
  if (!(marginS >= 0)) { S.message = '前后多留的秒数不能为负'; S.failed = true; paintMessage(); return; }
  $('rec-pull').disabled = true;
  $('rec-pull').textContent = '拉取中…';
  await busy(async () => {
    const result = await api('/api/recordings/pull', {station: S.station, results, okFraction, marginS,
      since: localToIso($('rec-since').value), until: localToIso($('rec-until').value)});
    const parts = [`选中 ${result.cycles} 轮`, `新拉回 ${result.pulled.length} 段`];
    if (result.skipped?.length) parts.push(`${result.skipped.length} 段已在收件箱`);
    if (result.missing?.length) parts.push(`${result.missing.length} 轮在 Orin 上没有录像（没开录像、被配额删了或还没收尾）`);
    return `已完成：${parts.join('，')}`;
  });
  $('rec-pull').disabled = false;
  $('rec-pull').textContent = '拉取';
}

async function register(file) {
  const by = $('rec-by').value.trim();
  const purpose = S.purposes[file];
  if (!by) { S.message = '请填写登记人'; S.failed = true; paintMessage(); $('rec-by').focus(); return; }
  if (!purpose) { S.message = '请先为这段录像选择用途'; S.failed = true; paintMessage(); return; }
  await busy(async () => {
    await api('/api/recordings/register', {station: S.station, file, purpose, by});
    return `已登记为${PURPOSE_LABELS[purpose]}录像：${file}`;
  });
}

async function createRun(file, cycle) {
  await busy(async () => {
    const result = await api('/api/recordings/run', {station: S.station, file, cycle});
    if (S.openRun) { S.openRun(result.id); return `已建运行 ${result.id}`; }
    return `已建运行 ${result.id}，到“运行与回放”查看`;
  });
}
