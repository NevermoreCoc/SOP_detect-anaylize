// 边缘端接入信息：按工位维护，也可新增独立边缘端。
// 这里保存的地址是“视频源”MVS/USB 预览取流、“模型库”上传转换和“工位下发”的统一目标；
// 存在 platform_data/edges.json，页面保存的地址优先于启动参数 --edge。
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

const S = {edges: [], editing: null, form: null, messages: {}, busy: {}, probe: {}, probing: {},
  notice: '', noticeOk: true, ctx: null};

async function api(path, body, method) {
  const verb = method || (body === undefined ? 'GET' : 'POST');
  const response = await fetch(path, verb === 'GET' ? {} : {method: verb, headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

export async function open(ctx) {
  if (ctx) S.ctx = ctx;
  if (!$('edges').dataset.built) { build(); $('edges').dataset.built = '1'; }
  await refresh();
}

function changed() {
  document.dispatchEvent(new CustomEvent('sop:resources-changed'));
}

function build() {
  $('edges').innerHTML = `<div class="edges-page">
    <section class="panel resource-toolbar">
      <div class="push-intro"><h3>边缘端</h3>
        <p class="muted">每个工位对应一台边缘端，也可以新增不绑定工位的独立边缘端。填好地址（<code>http://主机:端口</code>）保存后可测试连通性；
          这里保存的是视频源预览取流、模型上传转换与工位下发的统一目标。</p></div>
      <button class="primary" data-act="add">＋ 新增边缘端</button>
    </section>
    <p id="edge-notice" class="push-message" hidden></p>
    <div id="edge-list" class="edge-list"></div>
    <dialog id="edge-dialog" class="dialog resource-dialog"></dialog>
  </div>`;
  const page = $('edges');
  $('edge-dialog').addEventListener('cancel', event => { event.preventDefault(); closeEditor(); });
  page.oninput = event => {
    const key = event.target.dataset.efield;
    if (key && S.form) S.form[key] = event.target.value;
  };
  page.onclick = event => {
    const button = event.target.closest('[data-act]');
    if (!button) return;
    const act = button.dataset.act;
    if (act === 'add') { startAdd(); return; }
    if (act === 'cancel-edit') { closeEditor(); return; }
    if (act === 'save-edit') { saveEditor(); return; }
    if (act === 'test-edit') { testEditor(); return; }
    const station = button.dataset.station;
    if (act === 'edit') { startEdit(station); return; }
    if (act === 'test') testStation(station);
    if (act === 'upload') S.ctx?.uploadModel?.(button.dataset.url || '');
    if (act === 'clear') clear(station);
  };
}

async function refresh() {
  try {
    S.edges = (await api('/api/edges')).edges || [];
  } catch (error) {
    S.edges = [];
    S.notice = `边缘端列表读取失败：${error.message}`; S.noticeOk = false;
  }
  render();
  changed();
}

function state(edge) {
  if (S.probing[edge.station]) return {label: '测试中…', cls: ''};
  if (S.probe[edge.station]?.ok) return {label: '连通', cls: 'ok'};
  if (S.probe[edge.station]?.error) return {label: '连不上', cls: 'warn'};
  if (!edge.url) return {label: '未配地址', cls: 'warn'};
  return {label: '待测试', cls: ''};
}

function probeLine(edge) {
  const probe = S.probe[edge.station];
  if (S.probing[edge.station]) return '<p class="edge-result">正在测试连通性…</p>';
  if (!probe) return '';
  if (!probe.ok) return `<p class="edge-result err">连接失败：${esc(probe.error || '未知原因')}</p>`;
  const parts = [`连接正常（${esc(probe.latencyMs ?? '?')} ms）`];
  const deploy = probe.deploy;
  if (probe.hasStation && deploy) {
    parts.push(`边缘端上工艺 ${esc(deploy.recipe?.id)} v${esc(deploy.recipe?.version)} · 工位绑定 ${esc(deploy.binding?.id)} v${esc(deploy.binding?.version)}`);
  } else parts.push(esc(probe.message || ''));
  if (probe.errors?.length) parts.push(`边缘端报配置问题：${esc(probe.errors.join('；'))}`);
  return `<p class="edge-result ok">${parts.join(' · ')}</p>`;
}

function paintNotice() {
  const ok = Boolean(S.noticeOk);
  for (const id of ['edge-notice', 'edge-dialog-note']) {
    const box = $(id);
    if (!box) continue;
    box.hidden = !S.notice;
    box.className = `push-message ${ok ? 'push-done' : 'push-error'}`;
    box.textContent = S.notice || '';
  }
}

function startAdd() {
  S.editing = '__new__';
  S.form = {name: '', url: '', token: '', note: ''};
  S.notice = '';
  renderEditor();
}

function startEdit(station) {
  const edge = S.edges.find(e => e.station === station);
  if (!edge) return;
  S.editing = station;
  S.form = {name: edge.name || '', url: edge.url || '', token: edge.token || '', note: edge.note || ''};
  S.notice = '';
  renderEditor();
}

function closeEditor() {
  S.editing = null;
  S.form = null;
  S.notice = '';
  paintNotice();
  renderEditor();
}

function renderEditor() {
  const box = $('edge-dialog');
  if (!box) return;
  if (!S.editing || !S.form) {
    if (box.open) box.close();
    box.innerHTML = '';
    return;
  }
  const isNew = S.editing === '__new__';
  const busy = Boolean(S.busy[S.editing]);
  box.innerHTML = `<form id="edge-form">
    <div class="dialog-head"><h2>${isNew ? '新增边缘端' : `编辑边缘端 · ${esc(S.edges.find(e => e.station === S.editing)?.stationName || S.editing)}`}</h2>
      <button type="button" class="dialog-x" data-act="cancel-edit" aria-label="关闭">✕</button></div>
    <p class="secondary">${isNew ? '独立边缘端不要求先有工位，保存后即可作为视频预览宿主与模型上传目标。' : '地址留空会回退到启动参数；保存后可在卡片上测试连接、上传模型。'}</p>
    <div class="form-row">
      <label>名称<input data-efield="name" value="${esc(S.form.name)}" maxlength="40" placeholder="如：2号边缘端" autocomplete="off"></label>
      <label>边缘端地址<input data-efield="url" value="${esc(S.form.url)}" placeholder="http://192.168.1.20:8780" autocomplete="off"></label>
    </div>
    <div class="form-row">
      <label>访问令牌<input data-efield="token" value="${esc(S.form.token)}" placeholder="留空＝用启动参数或 SOP_EDGE_TOKEN" autocomplete="off"></label>
      <label>备注<input data-efield="note" value="${esc(S.form.note)}" maxlength="120" placeholder="选填：机柜、位置…" autocomplete="off"></label>
    </div>
    <p id="edge-dialog-note" class="push-message" hidden></p>
    <div class="form-row dialog-actions">
      <button type="button" data-act="cancel-edit" ${busy ? 'disabled' : ''}>取消</button>
      ${isNew ? '' : `<button type="button" data-act="test-edit" ${busy || S.probing[S.editing] ? 'disabled' : ''}>${S.probing[S.editing] ? '测试中…' : '测试连接'}</button>`}
      <button class="primary" type="submit" ${busy ? 'disabled' : ''}>${busy ? '保存中…' : (isNew ? '保存新增' : '保存')}</button>
    </div>
    ${isNew ? '' : probeLine(S.edges.find(e => e.station === S.editing) || {station: S.editing})}
  </form>`;
  if (!box.open) box.showModal();
  $('edge-form').onsubmit = event => { event.preventDefault(); saveEditor(); };
  paintNotice();
}

function render() {
  paintNotice();
  renderEditor();
  const box = $('edge-list');
  if (!box) return;
  if (!S.edges.length) {
    box.innerHTML = '<p class="empty">还没有边缘端。点右上角“＋ 新增边缘端”添加一台，或先在“对象与工位”里建工位。</p>';
    return;
  }
  box.innerHTML = S.edges.map(edge => {
    const badge = state(edge);
    const busy = Boolean(S.busy[edge.station]);
    const message = S.messages[edge.station];
    const failed = message && !message.startsWith('已');
    const kind = edge.standalone ? '独立边缘端' : `工位 ${edge.stationName || edge.station}`;
    return `<article class="detail-card edge-card" data-station="${esc(edge.station)}">
      <div class="detail-head">
        <div class="station-title"><strong>${esc(edge.stationName || edge.station)}</strong>
          <span class="tag">${esc(kind)}</span></div>
        <span class="station-state ${badge.cls}">${esc(badge.label)}</span>
      </div>
      <div class="edge-endpoint"><code>${esc(edge.url || '尚未配置地址')}</code></div>
      <p class="muted edge-meta">${esc(edge.source || '尚未配置地址')}${edge.note ? ` · ${esc(edge.note)}` : ''}</p>
      ${message ? `<p class="push-message ${failed ? 'push-error' : 'push-done'}">${esc(message)}</p>` : ''}
      ${probeLine(edge)}
      <div class="form-row camera-actions">
        <button class="primary" data-act="test" data-station="${esc(edge.station)}" ${busy || !edge.url ? 'disabled' : ''}>${busy ? '测试中…' : '测试连接'}</button>
        <button data-act="upload" data-url="${esc(edge.url || '')}" ${!edge.url ? 'disabled title="先配置边缘端地址"' : ''}>上传模型</button>
        <button data-act="edit" data-station="${esc(edge.station)}" ${busy ? 'disabled' : ''}>编辑</button>
        ${edge.source === '页面配置' ? `<button data-act="clear" data-station="${esc(edge.station)}" ${busy ? 'disabled' : ''}>${edge.standalone ? '删除' : '清除'}</button>` : ''}
      </div>
    </article>`;
  }).join('');
}

function setNotice(text, ok = true) { S.notice = text; S.noticeOk = ok; paintNotice(); }

async function testStation(station) {
  S.probing[station] = true; delete S.probe[station]; render();
  try {
    S.probe[station] = await api(`/api/edges/${encodeURIComponent(station)}/test`, {});
  } catch (error) {
    S.probe[station] = {ok: false, error: error.message};
  } finally {
    delete S.probing[station];
  }
  render();
}

async function testEditor() {
  const station = S.editing;
  if (!station || station === '__new__') return;
  S.probing[station] = true; delete S.probe[station]; renderEditor();
  try {
    S.probe[station] = await api(`/api/edges/${encodeURIComponent(station)}/test`,
      {url: (S.form?.url || '').trim(), token: (S.form?.token || '').trim()});
  } catch (error) {
    S.probe[station] = {ok: false, error: error.message};
  } finally {
    delete S.probing[station];
  }
  render();
}

async function saveEditor() {
  if (!S.editing || !S.form) return;
  const isNew = S.editing === '__new__';
  const form = S.form;
  if (!(form.name || '').trim()) { setNotice('请填写边缘端名称', false); return; }
  if (!(form.url || '').trim()) { setNotice('请填写边缘端地址', false); return; }
  const station = isNew ? '__new__' : S.editing;
  S.busy[station] = true; render();
  try {
    const saved = isNew
      ? await api('/api/edges', {name: form.name, url: form.url, token: form.token || '', note: form.note || ''})
      : await api(`/api/edges/${encodeURIComponent(station)}`, {name: form.name, url: form.url, token: form.token, note: form.note}, 'PUT');
    S.busy[station] = false;
    S.editing = null; S.form = null;
    const savedId = saved?.station || station;
    S.messages[savedId] = isNew ? `已新增边缘端：${saved?.stationName || form.name}` : '已保存边缘端接入信息';
    if (!isNew) delete S.probe[savedId];
    S.notice = isNew ? `已新增边缘端「${saved?.stationName || form.name}」` : '已保存边缘端接入信息';
    S.noticeOk = true;
    await refresh();
  } catch (error) {
    S.busy[station] = false;
    S.notice = `${isNew ? '新增' : '保存'}失败：${error.message}`; S.noticeOk = false;
    render();
  }
}

async function clear(station) {
  const standalone = Boolean(S.edges.find(edge => edge.station === station)?.standalone);
  S.busy[station] = true; render();
  try {
    await api(`/api/edges/${encodeURIComponent(station)}`, undefined, 'DELETE');
    S.busy[station] = false;
    delete S.probe[station];
    delete S.messages[station];
    S.notice = standalone ? `已删除边缘端「${station}」` : '已清除页面配置（回退到启动参数）';
    S.noticeOk = true;
    await refresh();
  } catch (error) {
    S.busy[station] = false;
    S.notice = `清除失败：${error.message}`; S.noticeOk = false;
    render();
  }
}
