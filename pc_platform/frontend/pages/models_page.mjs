// Model library page: upload a .pt, send it to an 边缘端 for TensorRT conversion, inspect training info,
// and see which objects use it. The page never binds a model: objects pick models in 对象与工位.
// Models are shown as a matrix of cards, one card per weight file; every card shows all of its content.
import {KIND_NAMES, STATE_NAMES, canConvert, pcFilesText, targetStateText, objectsUsing, usage} from '../models/models_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} }};
async function api(path, body, method = 'POST') {
  const response = await fetch(path, body === undefined ? {} : {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

// ctx (from app.mjs): goto(mode) switches page; binding()/published() are the draft and published binding;
// flush() saves pending edits and reload() re-reads the draft after releasing an object from a model.
const S = {ctx: null, models: [], targets: [], edgeNames: {}, edges: [], note: '', releasing: null,
  syncing: false, seq: 0};
let built = false;
let pollTimer = 0;

const hasBusyTargets = () => S.models.some(model =>
  Object.values(model.conversions || {}).some(target => target.state === 'queued' || target.state === 'running'));

// 有边缘端在转换时自动轮询，转好或连不上就停；页面不在模型管理或浏览器不可见时不排队。
function schedulePoll() {
  clearTimeout(pollTimer);
  const pane = $('models');
  if (!hasBusyTargets() || document.hidden || !pane || pane.hidden) return;
  pollTimer = setTimeout(async () => {
    if (document.hidden || pane.hidden) return;
    await refresh({silent: true});
  }, 4000);
}

export async function open(ctx) {
  S.ctx = ctx;
  if (!built) { build(); built = true; }
  await refresh();
}

// 从“边缘端”卡片点“上传模型”直接进来：打开上传弹框并预选这台边缘端。
export async function openUploadFor(edgeUrl) {
  if (!built) return;
  await refreshTargets();
  S.edges = edgeUrl ? [edgeUrl] : [];
  openUpload();
  paintTargets();
}

// 切换工艺或发布后回到本页时重读列表，让“对象在用”与转换状态跟着变。
export async function reload() {
  if (built) await refresh();
}

function build() {
  $('models').innerHTML = `<section class="panel resource-toolbar">
      <div class="push-intro"><span class="tech-kicker">MODEL LIBRARY</span><h3>模型管理</h3>
        <p class="muted">模型库里每份权重一张卡片：介绍、各台边缘端的转换状态、被几个对象用；点“对象在用 N 个”可查看并解除占用。上传时可直接选目标边缘端（地址在“设备管理 → 边缘端”里配置）。</p></div>
      <div class="models-actions">
        <label class="inline">操作人<input id="model-by" maxlength="20" placeholder="选填，只记录" value="${esc(remember.get('sop-confirm-by'))}"></label>
        <button id="model-upload-open" class="primary">上传模型</button>
        <button id="model-refresh">刷新</button></div></section>
    <section class="model-view" id="model-view"></section>
    <dialog id="model-dialog" class="dialog"></dialog>`;
  $('model-by').oninput = e => remember.set('sop-confirm-by', e.target.value.trim());
  $('model-refresh').onclick = refresh;
  $('model-upload-open').onclick = openUpload;
  $('model-view').onclick = e => {
    const usageBadge = e.target.closest('[data-usage]');
    if (usageBadge) return openUsage(usageBadge.dataset.usage);
    const editNote = e.target.closest('[data-edit-note]');
    if (editNote) return openNote(editNote.dataset.editNote);
    const rename = e.target.closest('[data-rename]');
    if (rename) return openRename(rename.dataset.rename);
    const remove = e.target.closest('[data-delete]');
    if (remove) return openDelete(remove.dataset.delete);
    const convert = e.target.closest('[data-convert-edge]');
    if (convert) return convertOnEdge(convert.dataset.path, convert.dataset.convertEdge);
    const send = e.target.closest('[data-dispatch]');
    if (send) dispatchModel(send.dataset.path, send.dataset.dispatch);
    const refreshEdge = e.target.closest('[data-refresh-edge]');
    if (refreshEdge) refreshConversions(refreshEdge.dataset.path, refreshEdge.dataset.refreshEdge);
  };
}

async function refreshTargets() {
  try {
    const [targets, edges] = await Promise.all([api('/api/models/orin-targets'),
      api('/api/edges').catch(() => ({edges: []}))]);
    S.targets = targets.targets || [];
    S.edgeNames = {};
    for (const edge of edges.edges || []) {
      const label = edge.name || edge.stationName || edge.station;
      if (edge.url && label && !S.edgeNames[edge.url]) S.edgeNames[edge.url] = label;
    }
  } catch { /* 保留上一次的目标列表 */ }
}

function edgeLabel(url) {
  const raw = String(url || '').replace(/^https?:\/\//, '');
  const name = S.edgeNames[url];
  return name ? `${name} · ${raw}` : raw;
}

function onlineTag(target) {
  return target.online
    ? `<span class="target-state online">● 在线${target.latencyMs != null ? ` ${target.latencyMs}ms` : ''}</span>`
    : `<span class="target-state offline" title="${esc(target.error || '')}">● 离线</span>`;
}

function savedEdges() {
  try {
    const parsed = JSON.parse(remember.get('model-upload-edges') || '[]');
    if (Array.isArray(parsed)) return parsed;
  } catch {}
  const old = remember.get('model-upload-edge');
  return old ? [old] : [];
}

function targetSummary(edges) {
  if (!edges.length) return '只入 PC 模型库（不转换）';
  if (edges.length === 1) return edges[0];
  return `已选 ${edges.length} 台：${edges.map(url => url.replace(/^https?:\/\//, '')).join('、')}`;
}

// 目标用下拉多选：列出所有目标设备，在线绿色、离线红色；不选就是只入 PC 模型库。
function paintTargets() {
  const box = $('upload-edge');
  if (!box) return;
  const urls = new Set(S.targets.map(t => t.url));
  if (!S.edges.length) S.edges = savedEdges().filter(url => urls.has(url));
  S.edges = [...new Set(S.edges)].filter(url => urls.has(url));
  box.innerHTML = `<button type="button" class="target-toggle" aria-expanded="false">
      <span class="target-summary">${esc(targetSummary(S.edges))}</span><span class="target-caret">▾</span></button>
    <div class="target-menu" hidden>
      <label class="target-option"><input type="checkbox" data-edge="" ${S.edges.length ? '' : 'checked'}>
        <span>只入 PC 模型库（不转换）</span></label>
      ${S.targets.map(t => {
        const name = S.edgeNames[t.url];
        const label = name ? `（${name}）` : t.stations?.length ? `（${t.stations.join('、')}）` : '';
        return `<label class="target-option"><input type="checkbox" data-edge="${esc(t.url)}" ${S.edges.includes(t.url) ? 'checked' : ''}>
          <span class="target-url">${esc(t.url)}</span>${label ? `<span class="micro">${esc(label)}</span>` : ''}${onlineTag(t)}</label>`;
      }).join('')}
    </div>`;
  const toggle = box.querySelector('.target-toggle'), menu = box.querySelector('.target-menu');
  toggle.onclick = e => {
    e.stopPropagation();
    menu.hidden = !menu.hidden;
    toggle.setAttribute('aria-expanded', String(!menu.hidden));
  };
  box.onchange = e => {
    const input = e.target.closest('input[data-edge]');
    if (!input) return;
    const url = input.dataset.edge;
    if (!url) S.edges = [];
    else if (input.checked) S.edges = [...new Set([...S.edges, url])];
    else S.edges = S.edges.filter(item => item !== url);
    remember.set('model-upload-edges', JSON.stringify(S.edges));
    box.querySelectorAll('input[data-edge]').forEach(el => {
      el.checked = el.dataset.edge ? S.edges.includes(el.dataset.edge) : !S.edges.length;
    });
    box.querySelector('.target-summary').textContent = targetSummary(S.edges);
  };
}

document.addEventListener('click', e => {
  const box = $('upload-edge');
  if (!box || box.contains(e.target)) return;
  const menu = box.querySelector('.target-menu'), toggle = box.querySelector('.target-toggle');
  if (menu) menu.hidden = true;
  if (toggle) toggle.setAttribute('aria-expanded', 'false');
});

async function refresh(options = {}) {
  const silent = Boolean(options.silent);
  const mine = ++S.seq;
  // 已有卡片就保留着刷新，避免整页空白；首次进入才显示“正在读取模型…”。
  if (!S.models.length) $('model-view').innerHTML = '<div class="empty">正在读取模型…</div>';
  let data;
  try {
    data = await api('/api/models');   // 只读 PC 模型库与已有记录，不联网，先把卡片画出来
  } catch (error) {
    if (mine === S.seq && (!silent || !S.models.length)) {
      $('model-view').innerHTML = `<div class="empty">未能读取模型：${esc(error.message)}</div>`;
    }
    return;
  }
  if (mine !== S.seq) return;
  S.models = data.models || [];
  if (!silent) S.syncing = true;
  paintMatrix();
  // 目标在线状态与各台边缘端上的模型文件状态在后台检查，回来再更新卡片。
  if (!silent) {
    refreshTargets().then(() => {
      if (mine !== S.seq) return;
      paintTargets();
      paintMatrix();
    });
  }
  try {
    const synced = await api('/api/models?sync=1');
    if (mine !== S.seq) return;
    S.models = synced.models || [];
  } catch { /* 某台边缘端不可达也不影响 PC 卡片 */ }
  if (mine !== S.seq) return;
  S.syncing = false;
  paintMatrix();
  schedulePoll();
  document.dispatchEvent(new CustomEvent('sop:resources-changed'));
}

// 上传只在弹框里做：页面上只留一个按钮，卡片区整宽展示。
function openUpload() {
  openDialog(`<form id="upload-form" class="run-form">
    <h2>上传模型</h2>
    <p class="secondary">.pt（框检测或关键点）与 .onnx 用同一个上传口，可一次选一个或两个；选了目标边缘端就同时送过去，由它在本机转成 engine。上传只入库与转换，不绑定工位。</p>
    <label>模型文件（.pt / .onnx，可多选）<input id="model-file" type="file" accept=".pt,.onnx" multiple></label>
    <label>模型名称<input id="upload-name" maxlength="40" placeholder="选填，默认用文件名"></label>
    <label>模型介绍<textarea id="upload-note-text" rows="3" maxlength="200" placeholder="选填：训练数据、用途、适用场景…"></textarea></label>
    <div class="target-field"><span class="field-label">目标边缘端（下拉多选；每个目标标出是否在线）</span>
      <div id="upload-edge" class="target-dropdown"></div></div>
    <p id="dialog-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" data-close>取消</button>
      <button class="primary" type="submit">上传</button></div></form>`);
  paintTargets();
  // 目标在线状态后台刷新，不挡住弹框打开。
  refreshTargets().then(() => { if ($('upload-edge')) paintTargets(); });
  const box = $('model-file');
  box.onchange = () => {
    const picked = [...(box.files || [])];
    const first = picked.find(file => /\.pt$/i.test(file.name)) || picked[0];
    if (!$('upload-name').value.trim() && first) $('upload-name').value = first.name.replace(/\.(pt|onnx)$/i, '');
  };
  $('upload-form').onsubmit = uploadModel;
}

function dispatchNotes(data) {
  const list = Array.isArray(data.dispatches) ? data.dispatches : data.dispatch ? [data.dispatch] : [];
  if (!list.length) return [];
  const ok = list.filter(item => item.edge && !item.error);
  const bad = list.filter(item => item.error);
  const parts = [];
  if (ok.length) parts.push(ok.length === 1 ? `已送到 ${ok[0].edge}，engine 在边缘端本机转换` : `已送到 ${ok.length} 台边缘端，engine 在各自本机转换`);
  if (bad.length) parts.push(`送到边缘端失败：${bad.map(item => `${item.edge || ''}${item.error}`).join('；')}`);
  return parts;
}

async function dispatchToEdges(path, edges, by, note) {
  if (!by) return '没填操作人，未送到边缘端（在卡片上点“重送”可补送）';
  const ok = [], bad = [];
  for (const edge of edges) {
    try {
      await api('/api/models/dispatch', {weights: path, edge, by, note});
      ok.push(edge);
    } catch (error) {
      bad.push(`${edge}：${error.message}`);
    }
  }
  const parts = [];
  if (ok.length) parts.push(ok.length === 1 ? `已送到 ${ok[0]}` : `已送到 ${ok.length} 台边缘端`);
  if (bad.length) parts.push(`重送失败：${bad.join('；')}`);
  return parts.join('，');
}

async function uploadModel(event) {
  event.preventDefault();
  const picked = [...($('model-file').files || [])];
  const pt = picked.find(file => /\.pt$/i.test(file.name));
  const onnx = picked.find(file => /\.onnx$/i.test(file.name));
  const name = $('upload-name').value.trim();
  const intro = $('upload-note-text').value.trim();
  const by = remember.get('sop-confirm-by') || '';
  const edges = S.edges.filter(url => S.targets.some(t => t.url === url));
  const status = $('dialog-error'), submit = $('upload-form').querySelector('button[type=submit]');
  if (!pt && !onnx) { status.className = 'form-error'; status.textContent = '请选择要上传的 .pt 或 .onnx 文件'; return; }
  status.className = 'micro'; status.textContent = `正在上传 ${pt ? pt.name : onnx.name}${edges.length ? `，并送到 ${edges.length} 台边缘端转换` : ''}…`;
  submit.disabled = true;
  try {
    const parts = [];
    if (pt) {
      const query = new URLSearchParams({filename: pt.name, name, note: intro, by});
      for (const url of edges) query.append('edge', url);
      const response = await fetch(`/api/models/upload?${query}`, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: pt});
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
      parts.push(data.duplicate ? `这份权重已在库里：${data.path}` : `已上传：${data.name}（${KIND_NAMES[data.kind] || data.kind || '待转换确认'}）`);
      parts.push(...dispatchNotes(data));
      if (onnx) parts.push(await sendOnnx(data.path, onnx, edges, by, intro));
    } else {
      const query = new URLSearchParams({filename: onnx.name, name, by});
      const response = await fetch(`/api/models/upload?${query}`, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: onnx});
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
      parts.push(data.attached ? `已把 ONNX 补到模型：${data.name}` : `已上传 ONNX：${data.name}（缺少 .pt，暂不能转换）`);
      if (data.attached && edges.length) parts.push(await dispatchToEdges(data.path, edges, by, intro));
      else if (!data.attached && edges.length) parts.push('只有 ONNX，未送到边缘端');
    }
    S.note = parts.join('；');
    $('model-dialog').close();
    await refresh();
  } catch (error) {
    status.className = 'form-error';
    status.textContent = `上传失败：${error.message}`;
    submit.disabled = false;
  }
}

// 选填的 ONNX 存在权重旁边（同名不同后缀）；选了目标边缘端时再送一次，让它们连 ONNX 一起收下。
async function sendOnnx(path, onnx, edges, by, note) {
  const response = await fetch(`/api/models/onnx?${new URLSearchParams({weights: path})}`, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: onnx});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) return `ONNX 未上传：${data.error || response.statusText}`;
  if (!edges.length) return `已带 ONNX：${onnx.name}`;
  return `已带 ONNX：${onnx.name}，${await dispatchToEdges(path, edges, by, note)}`;
}

const inUse = m => m.usage ? m.usage.length > 0 : usage(m, S.ctx.published?.() || {}, S.ctx.binding?.() || {}).length > 0;
const usersOf = (m, published, draft) => m.usage
  ? m.usage.map(row => row.object)
  : [...new Set([...objectsUsing(published, m), ...objectsUsing(draft, m)])];

function paintMatrix() {
  if (!S.models.length) {
    $('model-view').innerHTML = '<div class="empty"><strong>还没有模型</strong><span>点右上角“上传模型”传已有权重。</span></div>';
    return;
  }
  const draft = S.ctx.binding?.() || {}, published = S.ctx.published?.() || {};
  const used = S.models.filter(inUse), rest = S.models.filter(m => !inUse(m));
  $('model-view').innerHTML = `${S.note ? `<p class="notice">${esc(S.note)}</p>` : ''}
    ${S.syncing ? '<p class="micro model-sync">正在检测各台边缘端的模型状态…</p>' : ''}
    <div class="model-matrix">${[...used, ...rest].map(m => card(m, published, draft)).join('')}</div>`;
}

// 一张卡片只放三件事：用户写的简介、PC/边缘端上的文件状态、被几个对象用（悬停看是哪些）。
// 卡片高度随内容，不再内部滚动，所有信息都看得到。
const canonicalPath = path => /^models\/[^/]+\/fit\/weights\/last\.pt$/.test(String(path || ''));

function card(m, published, draft) {
  const users = usersOf(m, published, draft), used = users.length > 0;
  const onlyOnnx = Boolean(m.files?.onnx && !m.files?.pt);
  const present = m.exists || onlyOnnx;
  return `<article class="model-card ${used ? 'in-use' : ''}">
    <header><div class="titles"><strong title="${esc(m.name)}">${esc(m.name)}</strong>
      ${canonicalPath(m.path) ? `<button class="link-button" data-rename="${esc(m.path)}">改名</button>` : ''}</div>
      <div class="badges"><span class="tag ${used ? 'blue' : ''}">${esc(KIND_NAMES[m.kind] || '未知')}</span>
        ${used ? `<button type="button" class="tag ok tag-button" data-usage="${esc(m.path)}" title="点击查看在用对象并解除占用">对象在用 ${users.length} 个</button>` : ''}${m.exists ? '' : `<span class="tag bad">${onlyOnnx ? '缺 .pt' : '文件不存在'}</span>`}</div></header>
    <div class="model-body">${noteBlock(m)}${pcFilesRow(m)}${orinRows(m)}</div>
    ${present ? `<footer><button class="link-button link-danger" data-delete="${esc(m.path)}">删除模型</button></footer>` : ''}</article>`;
}

// PC 端的文件情况：只拷到 PC、只有 onnx 或缺 pt 都在这里直接说明。
function pcFilesRow(m) {
  const onlyOnnx = Boolean(m.files?.onnx && !m.files?.pt);
  return `<p class="model-line"><span class="k">文件</span><span class="v">${onlyOnnx
    ? '<span class="rec-warning">仅 ONNX，缺少 .pt（无法转换；请补 .pt）</span>' : esc(pcFilesText(m))}</span></p>`;
}

// 简介：用户自己写的一句话；点“编辑”在弹框里改，保存后只影响展示，不碰绑定与识别。
function noteBlock(m) {
  return `<p class="model-note"><span class="note-text">${m.note
      ? esc(m.note) : '<span class="micro">还没有介绍，点“编辑”补一句</span>'}</span>
    <button class="link-button" data-edit-note="${esc(m.path)}">编辑</button></p>`;
}

function openNote(path) {
  const model = S.models.find(m => m.path === path) || {};
  openDialog(`<form id="note-form" class="run-form">
    <h2>编辑模型介绍</h2>
    <p class="secondary">${esc(model.name || '')} · 只影响本页展示，不改变工位绑定与识别。</p>
    <label>简介<textarea id="note-text" maxlength="200" rows="4"
      placeholder="用一句话介绍这个模型：训练数据、用途、适用场景…">${esc(model.note || '')}</textarea>
      <small>最多 200 字；留空保存即清除介绍。</small></label>
    <p id="dialog-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" data-close>取消</button>
      <button class="primary" type="submit">保存</button></div></form>`);
  $('note-form').onsubmit = async e => {
    e.preventDefault();
    try {
      await api('/api/models/note', {weights: path, note: $('note-text').value.trim(), by: remember.get('sop-confirm-by') || ''}, 'PUT');
      $('model-dialog').close();
      S.note = '已保存模型介绍';
      await refresh();
    } catch (error) {
      $('dialog-error').textContent = `保存失败：${error.message}`;
    }
  };
  const box = $('note-text');
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

// 改名：只改 PC 模型库里的目录名与展示名，不动权重内容；还有对象在用时后端会拒绝，先去对象与工位换模型。
function openRename(path) {
  const model = S.models.find(m => m.path === path) || {};
  openDialog(`<form id="rename-form" class="run-form">
    <h2>模型改名</h2>
    <p class="secondary">${esc(model.name || '')} · 改名会同时改 PC 模型库里的目录名；不能与已有模型重名，还有对象在用时要在“对象与工位”里先换成别的模型。</p>
    <label>模型名称<input id="rename-name" maxlength="40" value="${esc(model.name || '')}">
      <small>最多 40 字；文件名里的非法字符会替换成“-”。</small></label>
    <p id="dialog-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" data-close>取消</button>
      <button class="primary" type="submit">保存</button></div></form>`);
  $('rename-form').onsubmit = async e => {
    e.preventDefault();
    try {
      const result = await api('/api/models/rename', {weights: path, name: $('rename-name').value.trim(), by: remember.get('sop-confirm-by') || ''});
      $('model-dialog').close();
      S.note = result.oldName === result.name ? '模型名没有变化' : `已改名为 ${result.name}`;
      await refresh();
    } catch (error) {
      $('dialog-error').textContent = `改名失败：${error.message}`;
    }
  };
  const box = $('rename-name');
  box.focus();
  box.select();
}

// 删除：确认后同时删掉各台边缘端与 PC 上的权重、engine 与记录；还有对象占用时后端会拒绝。
function openDelete(path) {
  const model = S.models.find(m => m.path === path) || {};
  const edges = Object.keys(model.conversions || {});
  openDialog(`<form id="delete-form" class="run-form"><h2>删除模型</h2>
    <p class="secondary">${esc(model.name || '')} 会从 PC 模型库删除${edges.length ? `，并同时从这些边缘端删除权重与 engine：${edges.map(esc).join('、')}` : '（还没送到边缘端）'}。</p>
    <p class="micro">删除不可恢复；还有对象在用时不能删，要先在“对象与工位”里给这些对象换模型。</p>
    <p id="dialog-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" data-close>取消</button>
      <button class="primary danger" type="submit">确认删除</button></div></form>`);
  $('delete-form').onsubmit = async e => {
    e.preventDefault();
    try {
      const result = await api('/api/models/delete', {weights: path, by: remember.get('sop-confirm-by') || ''});
      $('model-dialog').close();
      S.note = `已删除 ${result.name}${result.edges?.length ? `，并从 ${result.edges.join('、')} 删除` : ''}`;
      await refresh();
    } catch (error) {
      $('dialog-error').textContent = error.message;
    }
  };
}

// 所有弹框共用同一个 <dialog>：渲染内容后打开；[data-close] 统一关闭。
function openDialog(html) {
  const dialog = $('model-dialog');
  dialog.innerHTML = html;
  dialog.querySelectorAll('[data-close]').forEach(button => { button.onclick = () => dialog.close(); });
  dialog.showModal();
}

// 对象在用：点卡片上的“对象在用 N 个”，列出在用对象与所在工位绑定，可逐个解除占用。
function openUsage(path) {
  const model = S.models.find(m => m.path === path) || {};
  const rows = model.usage || [];
  openDialog(`<div class="usage-dialog">
    <h2>对象在用 · ${esc(model.name || path)}</h2>
    <p class="secondary">解除占用会把该对象从这份模型上解除映射，写入工位绑定草稿；已发布版本需到“对象与工位”发布并下发后生效。</p>
    ${rows.length ? `<ul class="usage-list">${rows.map(row => `<li>
      <span class="usage-row"><strong>${esc(row.object)}</strong>
        <span class="micro">${esc(row.name || row.binding || '')} · ${row.source === 'published' ? '已发布' : '草稿'}</span></span>
      <button type="button" class="small-button" data-release-object="${esc(row.object)}" data-release-binding="${esc(row.binding || '')}" ${S.releasing ? 'disabled' : ''}>解除占用</button>
    </li>`).join('')}</ul>` : '<p class="empty">已经没有对象在用了。</p>'}
    <p id="usage-error" class="form-error" role="alert"></p>
    <div class="dialog-actions"><button type="button" data-close>关闭</button></div>
  </div>`);
  $('model-dialog').querySelectorAll('[data-release-object]').forEach(button => {
    button.onclick = () => releaseUsage(path, button.dataset.releaseObject, button.dataset.releaseBinding, button);
  });
}

async function releaseUsage(path, object, binding, button) {
  const dialog = $('model-dialog'), error = $('usage-error');
  S.releasing = object;
  dialog.querySelectorAll('[data-release-object]').forEach(b => { b.disabled = true; });
  if (button) button.textContent = '解除中…';
  try {
    // 先把对象页可能还没自动保存的草稿改动落盘，再在服务端解除占用，避免两处互相覆盖。
    await S.ctx?.flush?.();
    const result = await api('/api/models/release', {weights: path, object, binding: binding || '',
      by: remember.get('sop-confirm-by') || ''});
    const rows = result.released || [];
    S.note = rows.length && rows.every(row => row.already)
      ? `对象 ${object} 已在草稿里解除，发布并下发后生效`
      : rows.some(row => row.created)
        ? `已解除对象 ${object} 的占用并写入工位绑定草稿，发布并下发后生效`
        : `已解除对象 ${object} 对这份模型的占用`;
    S.releasing = null;
    await S.ctx?.reload?.();   // 同步 app 内存里的工位绑定草稿，对象 → 检测类别立即一致
    await refresh();
    const remaining = (S.models.find(m => m.path === path)?.usage || []).length;
    if (remaining) openUsage(path); else $('model-dialog').close();
  } catch (err) {
    S.releasing = null;
    if (error) error.textContent = `解除失败：${err.message}`;
    dialog.querySelectorAll('[data-release-object]').forEach(b => { b.disabled = false; });
    if (button) button.textContent = '解除占用';
  }
}

// 每台边缘端一行：地址、转换/拷贝状态、以及就地刷新/触发转换/重送；从未送达时直接给出可送达的目标。
function orinRows(m) {
  const targets = Object.entries(m.conversions || {});
  const canSend = m.exists && m.files?.pt !== false;
  if (!targets.length) {
    if (!canSend) {
      return `<p class="model-line"><span class="k">送达</span><span class="v">${m.files?.onnx
        ? 'PC 只有 ONNX，无法送到边缘端；请把 .pt 一起拷到 PC 模型库' : 'PC 上没有 .pt 权重，无法送到边缘端'}</span></p>`;
    }
    return `<p class="model-line"><span class="k">送达</span><span class="v">${S.targets.length
      ? S.targets.map(t => `<span class="send-target"><button class="link-button" data-dispatch="${esc(t.url)}" data-path="${esc(m.path)}">送到 ${esc(edgeLabel(t.url))}</button>${onlineTag(t)}</span>`).join(' ')
      : '还没有配置边缘端地址（在“设备管理 → 边缘端”里填）'}</span></p>`;
  }
  return targets.map(([url, t]) => {
    const state = t.state;
    const cls = state === 'done' ? 'ok' : state === 'failed' || state === 'missing' ? 'bad' : 'warn';
    const have = Object.keys(t.files || {}).filter(k => t.files[k]);
    const title = have.length ? `该边缘端上的文件：${have.join(' + ')}` : '';
    return `<div class="orin-row">
      <span class="orin-url" title="${esc(url)}">${esc(edgeLabel(url))}</span>
      <span class="tag ${cls}" ${title ? `title="${esc(title)}"` : ''}>${esc(targetStateText(t))}</span>
      <span class="orin-actions"><button class="link-button" data-refresh-edge="${esc(url)}" data-path="${esc(m.path)}">刷新</button>
        ${canConvert(t) ? `<button class="link-button" data-convert-edge="${esc(url)}" data-path="${esc(m.path)}">触发转换</button>` : ''}
        ${canSend ? `<button class="link-button" data-dispatch="${esc(url)}" data-path="${esc(m.path)}">重送</button>` : ''}</span>
      ${t.error ? `<span class="orin-error">${esc(t.error)}</span>` : ''}</div>`;
  }).join('');
}

async function convertOnEdge(path, url) {
  S.note = `正在让 ${edgeLabel(url)} 触发转换…`;
  paintMatrix();
  try {
    const result = await api('/api/models/convert', {weights: path, edge: url, by: remember.get('sop-confirm-by') || ''});
    S.note = `${edgeLabel(url)} 已开始转换：${STATE_NAMES[result.model?.state] || result.model?.state || '排队中'}`;
  } catch (error) {
    S.note = `触发转换失败：${error.message}`;
  }
  await refresh();
}

async function dispatchModel(path, url) {
  const by = remember.get('sop-confirm-by') || '';
  if (!by) { S.note = '请先在右上角填写操作人，再重新送达'; paintMatrix(); return; }
  try {
    await api('/api/models/dispatch', {weights: path, edge: url, by});
    S.note = `已送到 ${edgeLabel(url)}，engine 在边缘端本机转换`;
  } catch (error) {
    S.note = `送到边缘端失败：${error.message}`;
  }
  await refresh();
}

async function refreshConversions(path, url) {
  try {
    const result = await api('/api/models/conversions', {edge: url, weights: path});
    S.note = `已刷新 ${edgeLabel(url)} 的转换状态：${(result.models || []).map(m => targetStateText(m)).join('、') || '无记录'}`;
  } catch (error) {
    S.note = `刷新失败：${error.message}`;
  }
  await refresh();
}
