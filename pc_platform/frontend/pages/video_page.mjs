// 视频管理：参考海康视频接入平台，按接入类型配置相机连接信息，支持测试连接与实时预览。
// 保存进 platform_data/cameras.json（密码单独存 camera_secrets.json，仅本机预览用）；
// 工位与模型下发第 2 步从这里选一路相机源写进工位 source，随版本下发到边缘端与看板。
import {PROTOCOLS, buildSource, connectionFromSource, connectionSummary, defaultConnection,
  protocolLabel, protocolOf, sourcePreview} from '../models/camera_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

const S = {cameras: [], videos: [], draft: null, message: '', ok: true, busy: false,
  testBusy: false, preview: null};

async function api(path, body, method) {
  const verb = method || (body === undefined ? 'GET' : 'POST');
  const response = await fetch(path, verb === 'GET' ? {} : {method: verb, headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

export async function open() {
  if (!$('videos').dataset.built) { build(); $('videos').dataset.built = '1'; }
  await refresh();
}

function build() {
  $('videos').innerHTML = `<div class="cameras-page">
    <section class="panel resource-toolbar">
      <div class="push-intro"><h3>视频源</h3>
        <p class="muted">按接入类型配置视频连接信息：海康／大华 RTSP、通用 RTSP、MVS 工业相机、USB 相机与录像回放；
          保存前可测试连接、打开实时预览；MVS/USB 相机通过已配置的边缘端取流。保存后到“工位管理”选择下发，密码只保存在本机。</p></div>
      <button id="camera-new" class="primary" data-camera-new>＋ 新增相机源</button>
    </section>
    <p id="camera-message" class="push-message" hidden></p>
    <div id="camera-list" class="camera-list"></div>
    <dialog id="camera-editor-dialog" class="dialog resource-dialog"></dialog>
    <dialog id="camera-preview-dialog" class="dialog camera-preview-dialog"></dialog>
  </div>`;
  const page = $('videos');
  page.onclick = event => {
    if (event.target.closest('[data-camera-new]')) { openDraft(blankDraft()); return; }
    const edit = event.target.closest('[data-camera-edit]');
    if (edit) { openDraft(editDraft(find(edit.dataset.cameraEdit))); return; }
    const del = event.target.closest('[data-camera-del]');
    if (del) { remove(del.dataset.cameraDel); return; }
    const preview = event.target.closest('[data-camera-preview]');
    if (preview) { previewRecord(preview.dataset.cameraPreview); return; }
    const test = event.target.closest('[data-camera-test]');
    if (test) { testRecord(test.dataset.cameraTest); return; }
    if (event.target.closest('[data-camera-cancel]')) { closeEditor(); return; }
  };
  const editor = $('camera-editor-dialog');
  editor.addEventListener('cancel', event => { event.preventDefault(); closeEditor(); });
  const dialog = $('camera-preview-dialog');
  dialog.addEventListener('cancel', event => { event.preventDefault(); closePreview(); });
}

function openDraft(draft) {
  S.draft = draft;
  S.message = '';
  paintMessage();
  render();
}

function closeEditor() {
  S.draft = null;
  S.busy = false;
  S.testBusy = false;
  paintEditor();
  paintList();
}

function blankDraft() {
  return {id: '', name: '', note: '', connection: defaultConnection('hik'), password: '', hasPassword: false};
}
function editDraft(record) {
  return {id: record.id, name: record.name || '', note: record.note || '',
    connection: connectionFromSource(record), password: '', hasPassword: Boolean(record.hasPassword)};
}
function find(id) { return S.cameras.find(c => c.id === id); }
function videoName(video) {
  return video.name || String(video.path || '').split(/[\\/]/).pop() || String(video.sha256 || '').slice(0, 8);
}

async function refresh() {
  try {
    const [cameras, videos] = await Promise.all([api('/api/cameras'), api('/api/videos').catch(() => [])]);
    S.cameras = cameras.cameras || [];
    S.videos = Array.isArray(videos) ? videos : videos.videos || [];
  } catch (error) {
    S.cameras = []; S.videos = [];
    S.message = `相机源读取失败：${error.message}`; S.ok = false;
  }
  render();
  document.dispatchEvent(new CustomEvent('sop:resources-changed'));
}

function notify(text, ok) {
  S.message = text || '';
  S.ok = ok;
  paintMessage();
  paintDialogNote();
}

function paintMessage() {
  const box = $('camera-message');
  if (!box) return;
  box.hidden = !S.message;
  box.className = `push-message ${S.ok ? 'push-done' : 'push-error'}`;
  box.textContent = S.message || '';
}

function paintDialogNote() {
  const note = $('camera-dialog-note');
  if (!note) return;
  note.hidden = !S.message;
  note.className = `push-message ${S.ok ? 'push-done' : 'push-error'}`;
  note.textContent = S.message || '';
}

function render() {
  paintMessage();
  paintEditor();
  paintList();
}

function switchProtocol(old, protocol) {
  const next = defaultConnection(protocol);
  if (!old) return next;
  for (const key of ['host', 'port', 'username', 'transport', 'codec', 'decoder', 'serial', 'device']) {
    if (old[key] !== undefined && old[key] !== '' && next[key] !== undefined) next[key] = old[key];
  }
  if (protocol === 'rtsp' && (old.protocol === 'hik' || old.protocol === 'dahua')) next.url = sourcePreview(old);
  if (protocol === 'rtsp' && old.url) next.url = old.url;
  if (old.credentials) {
    next.credentials = old.credentials;
    if (protocol === 'dahua' && old.credentials === 'HIK_CAMERA') next.credentials = 'DAHUA_CAMERA';
    if (protocol === 'hik' && old.credentials === 'DAHUA_CAMERA') next.credentials = 'HIK_CAMERA';
  }
  return next;
}

function paintEditor() {
  const box = $('camera-editor-dialog');
  if (!box) return;
  if (!S.draft) {
    if (box.open) box.close();
    box.innerHTML = '';
    return;
  }
  const draft = S.draft, connection = draft.connection;
  box.innerHTML = `<form id="camera-form">
    <div class="dialog-head"><h2>${draft.id ? '编辑相机源' : '新增相机源'}</h2>
      <button type="button" class="dialog-x" data-camera-cancel aria-label="关闭">✕</button></div>
    <p class="secondary">先选接入类型，再填对应连接信息；可先“测试连接”或“预览”，确认画面后再保存。</p>
    <div class="form-row">
      <label>名称<input data-f="name" value="${esc(draft.name)}" maxlength="40" placeholder="如：1号工位海康" autocomplete="off"></label>
      <label>接入类型<select data-f="connection.protocol">${Object.entries(PROTOCOLS).map(([id, p]) =>
        `<option value="${id}" ${id === (connection.protocol || 'hik') ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}</select></label>
    </div>
    <div class="camera-fields">${connectionFields(draft)}</div>
    ${connection.protocol === 'hik' || connection.protocol === 'dahua'
      ? `<p class="camera-url-preview">将生成的 RTSP 地址：<code id="camera-url-preview">${esc(sourcePreview(connection))}</code></p>` : ''}
    <div class="form-row"><label>备注<input data-f="note" value="${esc(draft.note)}" maxlength="120" placeholder="选填：用途、机位…" autocomplete="off"></label></div>
    <p id="camera-dialog-note" class="push-message" hidden></p>
    <div class="form-row dialog-actions">
      <button type="button" data-camera-cancel>取消</button>
      <button type="button" id="camera-test-draft" ${S.testBusy ? 'disabled' : ''}>${S.testBusy ? '测试中…' : '测试连接'}</button>
      <button type="button" id="camera-preview-draft">预览</button>
      <button class="primary" type="submit" ${S.busy ? 'disabled' : ''}>${S.busy ? '保存中…' : '保存相机源'}</button>
    </div>
  </form>`;
  if (!box.open) box.showModal();
  box.querySelectorAll('[data-f]').forEach(input => {
    const key = input.dataset.f;
    const handler = () => {
      if (key === 'connection.protocol') {
        S.draft.connection = switchProtocol(S.draft.connection, input.value);
        S.draft.password = '';
        render();
      } else if (key.startsWith('connection.')) {
        const field = key.slice('connection.'.length);
        S.draft.connection[field] = input.value;
        const preview = $('camera-url-preview');
        if (preview) preview.textContent = sourcePreview(S.draft.connection);
      } else if (key === 'password') {
        S.draft.password = input.value;
      } else {
        S.draft[key] = input.value;
      }
    };
    if (input.tagName === 'SELECT') input.onchange = handler; else input.oninput = handler;
  });
  box.querySelector('#camera-test-draft').onclick = testDraft;
  box.querySelector('#camera-preview-draft').onclick = previewDraft;
  $('camera-form').onsubmit = save;
  paintDialogNote();
}

function passwordField(draft) {
  return `<label>密码<input type="password" data-f="password" value="${esc(draft.password)}" autocomplete="new-password"
    placeholder="${draft.hasPassword ? '已保存，留空保持不变' : '请输入相机密码（仅保存在本机）'}"></label>`;
}

function connectionFields(draft) {
  const c = draft.connection || {};
  const value = key => esc(c[key] ?? '');
  const protocol = c.protocol || 'rtsp';
  if (protocol === 'file') {
    const current = String(c.video ?? '');
    const missing = current && !S.videos.some(v => v.sha256 === current)
      ? `<option value="${esc(current)}" selected>当前录像 ${esc(current.slice(0, 8))}</option>` : '';
    return `<div class="form-row"><label>录像<select data-f="connection.video">${missing}${S.videos.map(v =>
      `<option value="${esc(v.sha256)}" ${v.sha256 === current ? 'selected' : ''}>${esc(videoName(v))} · ${esc(v.source || '')}</option>`).join('')
      || '<option value="">录像库还没有录像（到“录像收件箱”登记）</option>'}</select></label></div>`;
  }
  if (protocol === 'usb') {
    return `<div class="form-row">
      <label>设备<input data-f="connection.device" value="${value('device')}" placeholder="0 或 /dev/video0" autocomplete="off"></label>
      <label>宽<input data-f="connection.width" value="${value('width')}" placeholder="1280" inputmode="numeric" autocomplete="off"></label>
      <label>高<input data-f="connection.height" value="${value('height')}" placeholder="720" inputmode="numeric" autocomplete="off"></label>
      <label>帧率<input data-f="connection.fps" value="${value('fps')}" placeholder="30" inputmode="numeric" autocomplete="off"></label>
      <label>像素格式<input data-f="connection.fourcc" value="${value('fourcc')}" placeholder="MJPG" autocomplete="off"></label></div>`;
  }
  if (protocol === 'mvs') {
    return `<div class="form-row">
      <label>序列号<input data-f="connection.serial" value="${value('serial')}" placeholder="留空＝单机自动选择" autocomplete="off"></label>
      <label>宽<input data-f="connection.width" value="${value('width')}" placeholder="相机默认" inputmode="numeric" autocomplete="off"></label>
      <label>高<input data-f="connection.height" value="${value('height')}" placeholder="相机默认" inputmode="numeric" autocomplete="off"></label>
      <label>帧率<input data-f="connection.fps" value="${value('fps')}" placeholder="相机默认" inputmode="decimal" autocomplete="off"></label>
      <label>曝光(μs)<input data-f="connection.exposureUs" value="${value('exposureUs')}" placeholder="off 时生效" inputmode="decimal" autocomplete="off"></label>
      <label>增益<input data-f="connection.gain" value="${value('gain')}" placeholder="off 时生效" inputmode="decimal" autocomplete="off"></label>
      <label>自动曝光<select data-f="connection.exposureAuto">${['continuous', 'once', 'off'].map(v =>
        `<option value="${v}" ${v === (c.exposureAuto || 'continuous') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>自动增益<select data-f="connection.gainAuto">${['continuous', 'once', 'off'].map(v =>
        `<option value="${v}" ${v === (c.gainAuto || 'continuous') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <p class="muted camera-hint">MVS 工业相机由边缘端直连（USB3 Vision）；测试连接与预览会通过使用该相机源、且已配置边缘端地址的工位取流，需先在“工位管理”把相机源下发到边缘端。</p></div>`;
  }
  if (protocol === 'rtsp') {
    return `<div class="form-row">
      <label>RTSP 地址<input data-f="connection.url" value="${value('url')}"
        placeholder="rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101" autocomplete="off"></label>
      <label>凭据前缀<input data-f="connection.credentials" value="${value('credentials')}" placeholder="HIK_STATION40" autocomplete="off"></label>
      <label>用户名<input data-f="connection.username" value="${value('username')}" placeholder="预览用，默认 admin" autocomplete="off"></label>
      ${passwordField(draft)}
      <label>传输<select data-f="connection.transport">${['tcp', 'udp'].map(v =>
        `<option value="${v}" ${v === (c.transport || 'tcp') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>编码<select data-f="connection.codec">${['h264', 'h265'].map(v =>
        `<option value="${v}" ${v === (c.codec || 'h264') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>解码<select data-f="connection.decoder">${['auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg'].map(v =>
        `<option value="${v}" ${v === (c.decoder || 'auto') ? 'selected' : ''}>${v}</option>`).join('')}</select></label></div>`;
  }
  return `<div class="form-row">
      <label>设备 IP / 域名<input data-f="connection.host" value="${value('host')}" placeholder="192.168.1.64" autocomplete="off"></label>
      <label>端口<input data-f="connection.port" value="${value('port')}" placeholder="554" inputmode="numeric" autocomplete="off"></label>
      <label>通道号<input data-f="connection.channel" value="${value('channel')}" placeholder="1" inputmode="numeric" autocomplete="off"></label>
      <label>码流<select data-f="connection.stream">${[['main', '主码流'], ['sub', '子码流']].map(([id, label]) =>
        `<option value="${id}" ${id === (c.stream || 'main') ? 'selected' : ''}>${label}</option>`).join('')}</select></label>
    </div>
    <div class="form-row">
      <label>用户名<input data-f="connection.username" value="${value('username')}" placeholder="admin" autocomplete="off"></label>
      ${passwordField(draft)}
      <label>凭据前缀<input data-f="connection.credentials" value="${value('credentials')}" placeholder="${protocol === 'hik' ? 'HIK_STATION40' : 'DAHUA_STATION40'}" autocomplete="off"></label>
    </div>
    <div class="form-row">
      <label>传输协议<select data-f="connection.transport">${['tcp', 'udp'].map(v =>
        `<option value="${v}" ${v === (c.transport || 'tcp') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>视频编码<select data-f="connection.codec">${['h264', 'h265'].map(v =>
        `<option value="${v}" ${v === (c.codec || 'h264') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>解码方式<select data-f="connection.decoder">${['auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg'].map(v =>
        `<option value="${v}" ${v === (c.decoder || 'auto') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
    </div>`;
}

function draftPayload() {
  const built = buildSource(S.draft.connection);
  const payload = {source: built.source, connection: built.connection};
  if (built.connection.username) payload.username = built.connection.username;
  if (S.draft.id) payload.cameraId = S.draft.id;
  if (S.draft.password) payload.password = S.draft.password;
  return payload;
}

async function save(event) {
  event.preventDefault();
  let built;
  try { built = buildSource(S.draft.connection); }
  catch (error) { notify(error.message, false); return; }
  const body = {id: S.draft.id, name: (S.draft.name || '').trim(), note: (S.draft.note || '').trim(),
    source: built.source, connection: built.connection};
  if (!body.name) { notify('请填写相机源名称', false); return; }
  if (S.draft.password) body.password = S.draft.password;
  S.busy = true; render();
  try {
    await api('/api/cameras', body);
    S.draft = null; S.busy = false;
    notify(`已保存相机源「${body.name}」`, true);
    await refresh();
  } catch (error) {
    S.busy = false; S.ok = false; S.message = `保存失败：${error.message}`; render();
  }
}

async function testDraft() {
  let payload;
  try { payload = draftPayload(); }
  catch (error) { notify(error.message, false); return; }
  S.testBusy = true; paintEditor();
  try {
    const result = await api('/api/cameras/test', payload);
    notify(result.message || '连接成功', true);
  } catch (error) {
    notify(`测试连接失败：${error.message}`, false);
  } finally {
    S.testBusy = false; paintEditor();
  }
}

async function testRecord(id) {
  const record = find(id);
  if (!record) return;
  S.testBusy = true; paintList();
  try {
    const result = await api('/api/cameras/test', {cameraId: id});
    notify(`「${record.name || id}」${result.message || '连接成功'}`, true);
  } catch (error) {
    notify(`「${record.name || id}」测试连接失败：${error.message}`, false);
  } finally {
    S.testBusy = false; paintList();
  }
}

async function remove(id) {
  const record = find(id);
  if (!record) return;
  S.busy = true; render();
  try {
    await api(`/api/cameras/${encodeURIComponent(id)}`, undefined, 'DELETE');
    if (S.draft?.id === id) S.draft = null;
    S.busy = false;
    notify(`已删除相机源「${record.name || id}」`, true);
    await refresh();
  } catch (error) {
    S.busy = false; S.ok = false; S.message = `删除失败：${error.message}`; render();
  }
}

async function previewRecord(id) {
  const record = find(id);
  if (!record) return;
  await openPreview({cameraId: id}, `预览 · ${record.name || id}`);
}

async function previewDraft() {
  let payload;
  try { payload = draftPayload(); }
  catch (error) { notify(error.message, false); return; }
  await openPreview(payload, `预览 · ${(S.draft.name || '未命名相机').trim()}`);
}

async function openPreview(payload, title) {
  if (S.preview) closePreview();
  const dialog = $('camera-preview-dialog');
  dialog.innerHTML = `<div class="camera-preview-head"><h2>${esc(title)}</h2>
      <button type="button" data-preview-close>关闭</button></div>
    <p class="camera-preview-status" id="camera-preview-status">正在连接视频流…</p>
    <div class="camera-preview-stage" id="camera-preview-stage"></div>`;
  dialog.querySelector('[data-preview-close]').onclick = closePreview;
  if (!dialog.open) dialog.showModal();
  S.preview = {session: '', timer: 0};
  try {
    const result = await api('/api/cameras/preview', payload);
    if (!S.preview) return;
    const stage = $('camera-preview-stage');
    if (result.kind === 'video') {
      $('camera-preview-status').textContent = `录像回放：${result.name || ''}`;
      stage.innerHTML = `<video controls autoplay muted playsinline src="${esc(result.url)}"></video>`;
      return;
    }
    S.preview.session = result.session;
    stage.innerHTML = `<img alt="视频预览" src="${esc(result.url)}?t=${Date.now()}">`;
    pollPreview(result.session);
  } catch (error) {
    const line = $('camera-preview-status');
    if (line) line.textContent = `预览失败：${error.message}`;
  }
}

function pollPreview(session) {
  clearTimeout(S.preview?.timer);
  const tick = async () => {
    if (!S.preview || S.preview.session !== session) return;
    try {
      const status = await api(`/api/cameras/preview/${encodeURIComponent(session)}`);
      if (!S.preview || S.preview.session !== session) return;
      const line = $('camera-preview-status');
      if (status.state === 'error') {
        if (line) line.textContent = `预览失败：${status.error || '未知错误'}`;
        stopPreviewSession();
        return;
      }
      if (status.state === 'live') {
        const size = status.size ? `（${status.size[0]}×${status.size[1]}）` : '';
        if (line) line.textContent = `实时预览中${size}`;
      } else if (line) line.textContent = '正在连接视频流…';
    } catch (error) {
      const line = $('camera-preview-status');
      if (line) line.textContent = `预览已结束：${error.message}`;
      return;
    }
    if (S.preview && S.preview.session === session) S.preview.timer = setTimeout(tick, 800);
  };
  S.preview.timer = setTimeout(tick, 300);
}

function stopPreviewSession() {
  if (!S.preview) return;
  clearTimeout(S.preview.timer);
  const session = S.preview.session;
  S.preview.session = '';
  if (session) fetch(`/api/cameras/preview/${encodeURIComponent(session)}`, {method: 'DELETE'}).catch(() => {});
}

function closePreview() {
  const dialog = $('camera-preview-dialog');
  stopPreviewSession();
  S.preview = null;
  if (dialog?.open) dialog.close();
  if (dialog) dialog.innerHTML = '';
}

function summaryText(record) {
  const connection = connectionFromSource(record);
  if (protocolOf(record) === 'file') {
    const found = S.videos.find(v => v.sha256 === connection.video);
    return `录像回放 · ${found ? videoName(found) : String(connection.video || '').slice(0, 8) || '未选录像'}`;
  }
  return connectionSummary(connection);
}

function paintList() {
  const box = $('camera-list');
  if (!box) return;
  if (!S.cameras.length) {
    box.innerHTML = '<p class="empty">还没有相机源。点右上角“＋ 新增相机源”添加第一路相机。</p>';
    return;
  }
  box.innerHTML = `<div class="camera-grid">${S.cameras.map(record => {
    return `<article class="detail-card camera-card" data-camera="${esc(record.id)}">
      <div class="detail-head"><div class="station-title"><strong>${esc(record.name || record.id)}</strong>
        <span class="tag blue">${esc(protocolLabel(record))}</span></div>
        <span class="muted">${esc(record.id)}</span></div>
      <p class="muted">${esc(summaryText(record))}</p>
      ${record.hasPassword ? '<p class="micro">已保存本机密码（仅预览用，不下发）</p>' : ''}
      ${record.note ? `<p class="muted">备注：${esc(record.note)}</p>` : ''}
      <div class="form-row camera-actions">
        <button data-camera-preview="${esc(record.id)}">预览</button>
        <button data-camera-test="${esc(record.id)}" ${S.testBusy ? 'disabled' : ''}>测试连接</button>
        <button data-camera-edit="${esc(record.id)}">编辑</button>
        <button data-camera-del="${esc(record.id)}" ${S.busy ? 'disabled' : ''}>删除</button>
      </div>
    </article>`;
  }).join('')}</div>`;
}
