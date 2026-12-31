// 工位与模型下发页：左侧选工位，右侧按顺序配置边缘端地址、相机源与录像、下发版本。
// 地址存在 PC 的 platform_data/edges.json（页面保存的优先于启动参数 --edge），改完立即生效。
// 看板地址存在 platform_data/board.json（页面优先于 --board）：下发工位时同时发一份到看板。
// 相机源写回 app/stations/<id>.json 的 source。判定与识别都在边缘端上完成，本页只做编排与下发。
// 录像设置写回同一文件的 recording 段（档位见 app/station/recording.py），随“下发版本”到边缘端。
import {describeEstimate, FIELDS as REC_FIELDS, formatBytes, matchPreset, recordingFromForm} from '../models/recording_model.mjs';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const remember = {get(k) { try { return localStorage.getItem(k) || ''; } catch { return ''; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} }};

const S = {stations: [], videos: [], cameras: [], edgeDevices: [], selected: null, busy: null, messages: {}, form: {}, probe: {},
  probing: {}, live: {}, sourceOpen: false, report: null, exceptions: [], reportOpen: false,
  board: null, videoBusy: {}, recording: {presets: [], default: 'standard'}};
const VIDEO_ACCEPT = '.mp4,.mkv,.avi,.mov,.m4v,.ts,.flv,.webm,.mpg,.mpeg,.wmv,video/*';

async function api(path, body, method) {
  const verb = method || (body === undefined ? 'GET' : 'POST');
  const response = await fetch(path, verb === 'GET' ? {} : {method: verb, headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

export async function open() {
  if (!$('stations').dataset.built) { build(); $('stations').dataset.built = '1'; }
  await refresh();
  loadLive(S.selected);
  ensureProbe(S.stations.find(s => s.id === S.selected));
  // 每 15 秒刷新一次实时状态：边缘端恢复后，记下的“启动”意图会自动补发。
  if (!S.timer) {
    S.timer = setInterval(() => {
      if (!document.hidden && !S.busy && S.selected) loadLive(S.selected);
    }, 15000);
  }
}

function build() {
  $('stations').innerHTML = `<div class="stations-page">
    <section class="panel station-push-head">
      <div class="push-intro"><span class="tech-kicker">STATION CONTROL</span><h2>工位管理</h2>
        <p class="muted">按顺序操作：① 选工位并“测试连接”确认边缘端可达；② 需要时改相机源与录像；
          ③ 发布新版本后下发版本（工艺与工位绑定）。下发会同时同步看板，边缘端按新版本重载；模型权重在“模型管理”上传时已送到边缘端。</p></div>
      <label>操作人<input id="push-by" value="${esc(remember.get('push-operator'))}" placeholder="填写操作人" autocomplete="off"></label>
      <label>说明<input id="push-note" placeholder="换型下发" autocomplete="off"></label>
      <label>看板地址<input id="board-url" placeholder="http://192.168.1.10:8766" autocomplete="off"></label>
      <button id="board-save" title="保存后，下发工位时同时发一份到看板">保存看板地址</button>
      <p class="muted" id="board-hint"></p>
    </section>
    <div class="push-layout">
      <aside class="panel station-list"><h3>工位</h3><div id="station-list"></div></aside>
      <section id="station-detail" class="station-detail"></section>
    </div>
    <details class="panel report-panel" id="report-panel-open">
      <summary><span>下发留痕与异常</span><span class="muted" id="report-summary"></span></summary>
      <div id="report-body"><p class="empty">展开后加载…</p></div>
    </details>
  </div>`;
  $('push-by').oninput = e => remember.set('push-operator', e.target.value.trim());
  $('board-save').onclick = saveBoard;
  const page = $('stations');
  page.onclick = e => {
    const pick = e.target.closest('[data-pick]');
    if (pick) {
      S.selected = pick.dataset.pick;
      render(); loadLive(S.selected);
      ensureProbe(S.stations.find(s => s.id === S.selected));
      return;
    }
    const button = e.target.closest('[data-act]');
    if (!button || !button.dataset.station) return;
    const {act, station} = button.dataset;
    if (act === 'testEdge') testEdge(station);
    if (act === 'clearEdge') clearEdge(station);
    if (act === 'saveSource') saveSource(station);
    if (act === 'linkVideo') linkVideo(station);
    if (act === 'saveRecording') saveRecording(station);
    if (act === 'push') push(station);
    // station 是 data-station 里的工位 id（字符串），要取最新版本得从列表里找工位对象。
    if (act === 'pushLatest') push(station, S.stations.find(s => s.id === station)?.latest);
    if (act === 'control') control(station, button.dataset.control);
    if (act === 'live') loadLive(station);
  };
  page.oninput = e => {
    const key = e.target.dataset.field;
    const holder = e.target.closest('[data-station]');
    if (!key || !holder) return;
    (S.form[holder.dataset.station] ??= {})[key] = e.target.value;
    if (key.startsWith('rec.')) paintEstimate(holder.dataset.station);
  };
  // 切换“相机/录像”要换字段，重新渲染时记住已填内容与折叠状态。
  page.onchange = e => {
    const holder = e.target.closest('[data-station]');
    if (!holder) return;
    if (e.target.dataset.videoFile !== undefined) {
      importVideo(holder.dataset.station, e.target.files?.[0]);
      return;
    }
    if (e.target.dataset.edgePick !== undefined) {
      const url = e.target.value;
      (S.form[holder.dataset.station] ??= {}).edge = url;
      render();
      return;
    }
    const key = e.target.dataset.field;
    if (key === 'src.camera') { applyCamera(holder.dataset.station, e.target.value); return; }
    if (!['src.kind', 'rec.choice'].includes(key)) return;
    if (key === 'src.kind') (S.form[holder.dataset.station] ??= {})['src.camera'] = '';
    (S.form[holder.dataset.station] ??= {})[key] = e.target.value;
    if (key === 'rec.choice') S.recordingOpen = true;   // 换档位要重画，别把卡片收起来
    render();
  };
  $('report-panel-open').addEventListener('toggle', e => {
    S.reportOpen = e.target.open;
    if (e.target.open && !S.report) refreshReport();
  });
}

async function refresh() {
  try {
    S.stations = (await api('/api/stations')).stations || [];
  } catch (error) {
    S.stations = [];
    S.messages = {};
    $('station-list').innerHTML = `<p class="push-error">工位列表读取失败：${esc(error.message)}</p>`;
    $('station-detail').innerHTML = '';
    return;
  }
  try { S.board = await api('/api/settings/board'); } catch { S.board = null; }
  try { S.recording = await api('/api/recordings/settings'); } catch { S.recording = {presets: [], default: 'standard'}; }
  try {
    const videos = await api('/api/videos');
    S.videos = Array.isArray(videos) ? videos : videos.videos || [];
  } catch { S.videos = []; }
  try {
    const cameras = await api('/api/cameras');
    S.cameras = cameras.cameras || [];
  } catch { S.cameras = []; }
  try {
    const edges = await api('/api/edges');
    S.edgeDevices = edgeDeviceList(edges.edges || []);
  } catch { S.edgeDevices = []; }
  for (const station of S.stations) S.form[station.id] ??= {};
  await refreshReport();
  paintBoard();
  render();
}

// 看板地址：页面保存的值优先于启动参数，下发版本时同时发一份到看板。
function paintBoard(message, failed) {
  const input = $('board-url');
  const hint = $('board-hint');
  if (input && document.activeElement !== input) input.value = S.board?.url || '';
  if (!hint) return;
  if (message) { hint.textContent = message; hint.className = failed ? 'push-error' : 'push-done'; return; }
  hint.className = 'muted';
  hint.textContent = S.board?.url
    ? `当前看板：${S.board.url}（${S.board.source || '已配置'}）；下发版本会同时发一份过去`
    : '还没有配置看板地址：下发版本只发到边缘端';
}

async function saveBoard() {
  const url = ($('board-url').value || '').trim();
  try {
    S.board = url ? await api('/api/settings/board', {url}, 'PUT')
      : await api('/api/settings/board', undefined, 'DELETE');
    paintBoard(S.board.url ? `看板地址已保存：${S.board.url}` : '已清除看板地址', false);
  } catch (error) {
    paintBoard(`看板地址保存失败：${error.message}`, true);
  }
  await refreshReport();
}

async function refreshReport() {
  try {
    S.report = await api('/api/reports/dispatch');
    S.exceptions = (await api('/api/exceptions?limit=50')).exceptions || [];
  } catch (error) {
    S.report = null;
    S.exceptions = [];
    $('report-body').innerHTML = `<p class="push-error">下发记录读取失败：${esc(error.message)}</p>`;
    return;
  }
  renderReport();
}

function renderReport() {
  const body = $('report-body');
  const summary = $('report-summary');
  if (!body || !summary || !S.report) return;
  const totals = S.report.totals;
  summary.textContent = totals.total ? `共 ${totals.total} 次 · 成功 ${totals.ok} · 失败 ${totals.failed}` : '还没有下发记录';
  const kinds = {deploy: '版本', model: '模型', board: '看板同步', workorder: '工单（旧记录）'};
  const rows = S.report.byKind.map(r => `<tr><td>${esc(kinds[r.key] || r.key)}</td><td>${r.total}</td>
    <td>${r.ok}</td><td>${r.failed}</td><td>${r.failRate === null ? '—' : `${(r.failRate * 100).toFixed(1)}%`}</td></tr>`).join('');
  body.innerHTML = `<p class="muted">异常只记录下发接口实际返回的内容。</p>
    <div class="table-wrap"><table><thead><tr><th>类型</th><th>次数</th><th>成功</th><th>失败</th><th>失败率</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5">还没有下发记录</td></tr>'}</tbody></table></div>
    ${S.exceptions.length ? `<h3>最近的异常</h3><ul class="alerts">${S.exceptions.slice(-10).reverse().map(e =>
      `<li><b>${esc(kinds[e.kind] || e.kind)}</b> ${esc(e.station)} · ${esc(e.at)} · ${esc(e.error || '')}</li>`).join('')}</ul>`
      : '<p class="empty">没有异常。</p>'}`;
}

function version(deploy, key) {
  const entry = deploy?.[key];
  return entry ? `${esc(entry.id)} v${esc(entry.version)}` : '未设置';
}

// 发布新版本后，工位仍跑旧版本：在第 3 步提示，由下面的按钮决定是否下发。
function pendingLine(station) {
  const waiting = station.pending || {};
  const parts = [];
  if (waiting.recipe) parts.push(`工艺 v${esc(waiting.recipe.deployed ?? '—')} → v${esc(waiting.recipe.latest)}`);
  if (waiting.binding) parts.push(`工位绑定 v${esc(waiting.binding.deployed ?? '—')} → v${esc(waiting.binding.latest)}`);
  if (!parts.length) return '';
  return `<div class="push-new-version" role="status">
    <strong>有新发布的版本还没下发</strong>：${parts.join('、')}。
  </div>`;
}

function videoName(video) {
  return video.name || String(video.path || '').split(/[\\/]/).pop() || String(video.sha256 || '').slice(0, 8);
}

function sourceSummary(station) {
  const source = station.source || {};
  if (source.kind === 'rtsp') return `相机 RTSP · ${source.url || '未填地址'}`;
  if (source.kind === 'usb') return `USB 相机 · ${source.device ?? '未填设备'}`;
  if (source.kind === 'mvs') return `MVS 工业相机 · ${source.serial || '单机自动选择'}`;
  if (source.kind === 'file') {
    const found = S.videos.find(v => v.sha256 === source.video);
    return `录像回放 · ${found ? videoName(found) : String(source.video || '').slice(0, 8)}`;
  }
  return '未配置视频源';
}

// 连通性以“测试连接”的结果为准：没确认可达之前不下发版本和模型。
function linked(station) {
  return Boolean(station?.edge && S.probe[station.id]?.ok);
}

function stationState(station) {
  if (!station.edge) return '未配地址';
  if (S.probing[station.id]) return '正在连接…';
  const probe = S.probe[station.id];
  if (!probe) return '未测试连接';
  if (!probe.ok) return '连不上边缘端';
  return station.errors?.length ? '已连接 · 配置待修' : '已连接';
}

function listItem(station) {
  const selected = station.id === S.selected;
  const state = linked(station) && !(station.errors?.length) ? 'ok' : 'warn';
  return `<button class="station-item ${selected ? 'selected' : ''}" data-pick="${esc(station.id)}">
    <span class="station-item-name">${esc(station.name)}</span>
    <span class="station-item-meta">${esc(station.id)} · 工艺 v${esc(station.deploy?.recipe?.version ?? '—')} / 绑定 v${esc(station.deploy?.binding?.version ?? '—')}</span>
    ${Object.keys(station.pending || {}).length ? '<span class="station-item-new">有新版本待下发</span>' : ''}
    <span class="station-state ${state}">${stationState(station)}</span>
  </button>`;
}

function probeLine(station) {
  const result = S.probe[station.id];
  if (!result) {
    if (!station.edge) return '<p class="edge-result err">还没有配置边缘端地址，填好后先点“测试连接”</p>';
    return S.probing[station.id]
      ? `<p class="edge-result">正在自动测试 ${esc(station.edgeUrl)} …</p>`
      : `<p class="edge-result">已配置：${esc(station.edgeUrl)}（${esc(station.edgeSource || '')}），还没有测试连接</p>`;
  }
  if (!result.ok) return `<p class="edge-result err">连接失败：${esc(result.error || '')}；修好后重新点“测试连接”</p>`;
  const deploy = result.deploy;
  const parts = [`连接正常（${result.latencyMs} ms）`];
  if (result.hasStation && deploy) parts.push(`边缘端上工艺 ${esc(deploy.recipe?.id)} v${esc(deploy.recipe?.version)} · 工位绑定 ${esc(deploy.binding?.id)} v${esc(deploy.binding?.version)}`);
  else parts.push(esc(result.message || ''));
  if (result.errors?.length) parts.push(`边缘端报配置问题：${esc(result.errors.join('；'))}`);
  return `<p class="edge-result ok">${parts.join(' · ')}</p>`;
}

// 选中工位后自动探一次连通性，省掉“先手动测试”这一步；失败也不打扰，只在第 1 步显示原因。
async function ensureProbe(station) {
  if (!station?.edge || S.probe[station.id] || S.probing[station.id]) return;
  S.probing[station.id] = true;
  render();
  try {
    S.probe[station.id] = await api(`/api/stations/${station.id}/edge/test`, {url: station.edgeUrl});
  } catch (error) {
    S.probe[station.id] = {ok: false, error: error.message};
  } finally {
    delete S.probing[station.id];
  }
  render();
}

// 把“边缘端管理”里各工位的设备按地址去重成一个可选清单（同一台边缘端服务多个工位时合并）。
function edgeDeviceList(rows) {
  const map = new Map();
  for (const row of rows) {
    if (!row.url) continue;
    const found = map.get(row.url) || {url: row.url, name: '', stations: []};
    if (!found.name && row.name) found.name = row.name;
    if (!row.standalone) found.stations.push(row.stationName || row.station);
    map.set(row.url, found);
  }
  return [...map.values()].map(device => ({...device, label: device.name || device.stations.join('、')}));
}

// 第 1 步：从“边缘端管理”已配置的设备里选一台，自动填入地址；没配过就只显示手动输入。
function edgePicker(station) {
  if (!S.edgeDevices.length) return '';
  const form = S.form[station.id] || {};
  const current = form.edge ?? station.edgeUrl ?? '';
  return `<label>从边缘端管理选择<select data-edge-pick="1">
      <option value="">— 手动填写地址 —</option>
      ${S.edgeDevices.map(device =>
        `<option value="${esc(device.url)}" ${device.url === current ? 'selected' : ''}>${esc(device.label)}${device.stations.length ? `（${esc(device.stations.join('、'))}）` : ''}</option>`).join('')}
    </select></label>`;
}

const CAMERA_KINDS = {rtsp: 'RTSP', mvs: 'MVS', usb: 'USB', file: '录像回放'};

// 从“视频管理”的相机源清单里选一路，自动填入下方字段；再点“保存相机源”写进工位。
function cameraPicker(station) {
  const form = S.form[station.id] || {};
  const current = form['src.camera'] ?? '';
  const options = S.cameras.length
    ? `<option value="">— 手动填写（不选清单） —</option>${S.cameras.map(c =>
        `<option value="${esc(c.id)}" ${c.id === current ? 'selected' : ''}>${esc(c.name || c.id)}（${esc(CAMERA_KINDS[c.source?.kind] || c.source?.kind || '')}）</option>`).join('')}`
    : '<option value="">视频源里还没有相机源（到“设备管理 → 视频源”添加）</option>';
  return `<div class="form-row camera-pick"><label>从视频源选择
      <select data-field="src.camera" ${S.cameras.length ? '' : 'disabled'}>${options}</select></label></div>`;
}

function applyCamera(stationId, cameraId) {
  const camera = S.cameras.find(c => c.id === cameraId);
  const form = (S.form[stationId] ??= {});
  for (const key of Object.keys(form)) if (key.startsWith('src.')) delete form[key];
  if (!camera) { render(); return; }
  const source = camera.source || {};
  form['src.kind'] = source.kind || 'rtsp';
  for (const [key, value] of Object.entries(source)) if (key !== 'kind') form[`src.${key}`] = value;
  form['src.camera'] = cameraId;
  render();
}

function sourceFields(station) {
  const source = station.source || {};
  const form = S.form[station.id] || {};
  const pick = (key, fallback) => form[key] ?? source[key.replace('src.', '')] ?? fallback ?? '';
  if (pick('src.kind', 'rtsp') === 'file') {
    const busy = Boolean(S.videoBusy[station.id]);
    const current = pick('src.video');
    const missing = current && !S.videos.some(v => v.sha256 === current)
      ? `<option value="${esc(current)}" selected>当前录像 ${esc(String(current).slice(0, 8))}</option>` : '';
    return `<label>录像<select data-field="src.video">${missing}${S.videos.map(v =>
      `<option value="${esc(v.sha256)}" ${v.sha256 === current ? 'selected' : ''}>${esc(videoName(v))} · ${esc(v.source || '')}</option>`).join('')
      || '<option value="">视频库里还没有录像</option>'}</select></label>
      <label>选择本机录像<input type="file" data-video-file="1" accept="${VIDEO_ACCEPT}" ${busy ? 'disabled' : ''}></label>
      <label>或填本机路径<input data-field="src.path" value="${esc(form['src.path'] ?? '')}"
        placeholder="例如 D:\\录像\\测试.mkv" autocomplete="off"></label>
      <button data-act="linkVideo" data-station="${esc(station.id)}" ${busy ? 'disabled' : ''}>${busy ? '登记中…' : '登记路径'}</button>
      <p class="muted">支持 mp4 / mkv / avi / mov 等格式；切换不同录像后点“保存相机源”会自动下发，看板回放切到对应视频。</p>`;
  }
  if (pick('src.kind', 'rtsp') === 'usb') {
    return `<label>设备<input data-field="src.device" value="${esc(pick('src.device'))}"
        placeholder="0 或 /dev/video0" autocomplete="off"></label>
      <label>宽<input data-field="src.width" value="${esc(pick('src.width', 1280))}" inputmode="numeric" autocomplete="off"></label>
      <label>高<input data-field="src.height" value="${esc(pick('src.height', 720))}" inputmode="numeric" autocomplete="off"></label>
      <label>帧率<input data-field="src.fps" value="${esc(pick('src.fps', 30))}" inputmode="numeric" autocomplete="off"></label>
      <label>像素格式<input data-field="src.fourcc" value="${esc(pick('src.fourcc', 'MJPG'))}"
        placeholder="MJPG" autocomplete="off"></label>`;
  }
  if (pick('src.kind', 'rtsp') === 'mvs') {
    return `<label>序列号<input data-field="src.serial" value="${esc(pick('src.serial'))}"
        placeholder="留空＝单机自动选择" autocomplete="off"></label>
      <label>宽<input data-field="src.width" value="${esc(pick('src.width'))}" placeholder="相机默认" inputmode="numeric" autocomplete="off"></label>
      <label>高<input data-field="src.height" value="${esc(pick('src.height'))}" placeholder="相机默认" inputmode="numeric" autocomplete="off"></label>
      <label>帧率<input data-field="src.fps" value="${esc(pick('src.fps'))}" placeholder="相机默认" inputmode="decimal" autocomplete="off"></label>
      <label>曝光(μs)<input data-field="src.exposureUs" value="${esc(pick('src.exposureUs'))}"
        placeholder="off 时生效" inputmode="decimal" autocomplete="off"></label>
      <label>增益<input data-field="src.gain" value="${esc(pick('src.gain'))}"
        placeholder="off 时生效" inputmode="decimal" autocomplete="off"></label>
      <label>自动曝光<select data-field="src.exposureAuto">${['continuous', 'once', 'off'].map(v =>
        `<option value="${v}" ${v === pick('src.exposureAuto', 'continuous') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>自动增益<select data-field="src.gainAuto">${['continuous', 'once', 'off'].map(v =>
        `<option value="${v}" ${v === pick('src.gainAuto', 'continuous') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>`;
  }
  return `<label>RTSP 地址<input data-field="src.url" value="${esc(pick('src.url'))}"
      placeholder="rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/101" autocomplete="off"></label>
    <label>凭据前缀<input data-field="src.credentials" value="${esc(pick('src.credentials'))}"
      placeholder="HIK_STATION40" autocomplete="off"></label>
    <label>传输<select data-field="src.transport">${['tcp', 'udp'].map(v =>
      `<option value="${v}" ${v === pick('src.transport', 'tcp') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
    <label>解码<select data-field="src.decoder">${['auto', 'gstreamer-nv', 'gstreamer', 'ffmpeg'].map(v =>
      `<option value="${v}" ${v === pick('src.decoder', 'auto') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
    <label>编码<select data-field="src.codec">${['h264', 'h265'].map(v =>
      `<option value="${v}" ${v === pick('src.codec', 'h264') ? 'selected' : ''}>${v}</option>`).join('')}</select></label>`;
}

// 录像卡：选档位（标准／省空间／高清／自定义／关闭），自定义时可改各项；下方估算占用。
function recordingChoice(station) {
  return (S.form[station.id] || {})['rec.choice'] ?? matchPreset(station.recording, S.recording.presets);
}

function recordingDraft(station) {
  const form = S.form[station.id] || {};
  const choice = recordingChoice(station);
  if (choice !== 'custom') {
    const preset = S.recording.presets.find(p => p.id === choice);
    return preset || null;
  }
  const base = station.recording?.enabled ? station.recording
    : S.recording.presets.find(p => p.id === S.recording.default) || {};
  const out = {};
  for (const k of REC_FIELDS) out[k] = form[`rec.${k}`] ?? base[k] ?? '';
  return out;
}

function paintEstimate(stationId) {
  const station = S.stations.find(s => s.id === stationId);
  const el = document.getElementById('rec-estimate');
  if (station && el) el.textContent = describeEstimate(recordingDraft(station)) || '';
}

function recordingCard(station) {
  const choice = recordingChoice(station);
  const draft = recordingDraft(station);
  const busy = S.busy === station.id;
  const options = [...S.recording.presets.map(p => [p.id, p.label]), ['custom', '自定义'], ['off', '关闭录像']];
  const labels = {fps: '帧率', width: '宽度（留空＝原图）', bitrateKbps: '码率 kbps', quotaGB: '本机配额 GB', segmentS: '每段秒数'};
  const fields = choice === 'custom' ? REC_FIELDS.map(k => `<label>${labels[k]}<input data-field="rec.${k}"
      value="${esc(draft?.[k] ?? '')}" inputmode="decimal" autocomplete="off"></label>`).join('')
    : choice === 'off' ? ''
    : `<p class="muted">${esc(draft.fps)} 帧/秒 · 宽 ${esc(draft.width ?? '原图')} · ${esc(draft.bitrateKbps)} kbps ·
      本机配额 ${esc(draft.quotaGB)} GB · 每段 ${esc(draft.segmentS)} 秒</p>`;
  const saved = matchPreset(station.recording, S.recording.presets);
  const savedLabel = saved === 'off' ? '未开启' : saved === 'custom' ? '自定义'
    : (S.recording.presets.find(p => p.id === saved)?.label || saved);
  return `<details class="detail-card source-block" ${S.recordingOpen ? 'open' : ''} id="recording-card">
      <summary><h3>录像（供标注与追溯）</h3><span class="muted">当前：${esc(savedLabel)}</span></summary>
      <div class="form-row">
        <label>档位<select data-field="rec.choice">${options.map(([id, label]) =>
          `<option value="${esc(id)}" ${id === choice ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select></label>
        ${fields}
        <button data-act="saveRecording" data-station="${esc(station.id)}" ${busy ? 'disabled' : ''}>保存录像设置</button>
      </div>
      <p class="muted" id="rec-estimate">${esc(choice === 'off' ? '' : describeEstimate(draft))}</p>
      <p class="muted">边缘端识别的同时按设置录像，存成 5 分钟一段（附逐帧时间），超出本机配额从最旧的段删起；
        到“更多 → 录像收件箱”按轮结果拉回来标注。保存后到第 3 步下发版本才会发到边缘端。录像拍的是现场作业，开关与保留期按公司规定执行。</p>
    </details>`;
}

function detail(station) {
  const message = S.messages[station.id] || '';
  const failed = message && !message.startsWith('已');
  const busy = S.busy === station.id;
  const online = linked(station);
  const hasPending = Object.keys(station.pending || {}).length > 0;
  const canSend = online && !busy && !(station.errors?.length);
  const form = S.form[station.id] || {};
  const kind = form['src.kind'] ?? station.source?.kind ?? 'rtsp';
  const latest = station.latest || {};
  const needLink = station.edge && !online
    ? '<p class="push-hint">先在第 1 步“测试连接”确认边缘端可达，再下发。</p>' : '';
  return `<div data-station="${esc(station.id)}">
    <header class="detail-head">
      <div class="station-title"><strong>${esc(station.name)}</strong><span class="muted">${esc(station.id)}</span></div>
      <span class="station-state ${online && !station.errors?.length ? 'ok' : 'warn'}">${stationState(station)}</span>
    </header>
    ${station.errors?.length ? `<p class="push-error">工位配置有问题：${esc(station.errors.join('；'))}</p>` : ''}
    ${message ? `<p class="push-message ${failed ? 'push-error' : 'push-done'}">${esc(message)}</p>` : ''}

    <section class="detail-card"><h3>1 · 连接边缘端（先确认可达）</h3>
      <div class="form-row">
        ${edgePicker(station)}
        <label>边缘端地址<input data-field="edge" value="${esc(form.edge ?? station.edgeUrl ?? '')}"
          placeholder="http://192.168.1.20:8780" autocomplete="off"></label>
        <button class="primary" data-act="testEdge" data-station="${esc(station.id)}" ${busy ? 'disabled' : ''}
          title="保存这个地址并测试连通性">${busy ? '测试中…' : '测试连接'}</button>
        ${station.edgeSource === '页面配置' ? `<button data-act="clearEdge" data-station="${esc(station.id)}" ${busy ? 'disabled' : ''}>清除</button>` : ''}
      </div>
      ${probeLine(station)}
      <p class="muted">只有连通性确认后才能下发版本与运行控制；连不上时下面各步的按钮会变灰。</p>
    </section>

    <details class="detail-card source-block" ${S.sourceOpen ? 'open' : ''}>
      <summary><h3>2 · 相机源</h3><span class="muted">${esc(sourceSummary(station))}</span></summary>
      ${cameraPicker(station)}
      <div class="form-row">
        <label>类型<select data-field="src.kind">
          <option value="rtsp" ${kind === 'rtsp' ? 'selected' : ''}>RTSP 相机</option>
          <option value="mvs" ${kind === 'mvs' ? 'selected' : ''}>MVS 工业相机（USB3 Vision，边缘端直连）</option>
          <option value="usb" ${kind === 'usb' ? 'selected' : ''}>USB 相机（UVC，边缘端直连）</option>
          <option value="file" ${kind === 'file' ? 'selected' : ''}>录像回放</option>
        </select></label>
        ${sourceFields(station)}
        <button data-act="saveSource" data-station="${esc(station.id)}" ${busy ? 'disabled' : ''}>保存相机源</button>
      </div>
      <p class="muted">保存只是写回 PC 配置，后面在第 3 步下发版本时才同步到看板与边缘端。密码不写进配置：用凭据前缀读环境变量
        <code>前缀_USER</code>／<code>前缀_PASSWORD</code>，或写 platform_data/stations/${esc(station.id)}/secrets.json。
        切换不同离线录像后重新下发，看板回放与边缘端识别都会切到对应的视频。
        MVS 工业相机填相机序列号（边缘端上 <code>probe_stream.py</code> 或 MVS 客户端可查，留空表示单机自动选择）；UVC 相机填边缘端上的序号或设备节点（<code>v4l2-ctl --list-devices</code> 可查）。这里的相机源会随下发合并进边缘端的本地工位配置，取值与边缘端的校验一致。</p>
    </details>

    ${recordingCard(station)}

    <section class="detail-card"><h3>3 · 下发版本（工艺与工位绑定）</h3>
      <p class="muted">工位运行：工艺 ${version(station.deploy, 'recipe')} · 工位绑定 ${version(station.deploy, 'binding')}<br>
        最新已发布：工艺 v${esc(latest.recipe?.version ?? '—')} · 工位绑定 v${esc(latest.binding?.version ?? '—')}</p>
      ${hasPending ? pendingLine(station) : '<p class="muted">工位已是最新发布版本。</p>'}
      <div class="form-row">
        <button class="primary" data-act="pushLatest" data-station="${esc(station.id)}" ${hasPending && canSend ? '' : 'disabled'}
          title="${hasPending ? '把最新发布的工艺与工位绑定下发到边缘端（并同步看板）' : '没有待下发的新版本'}">${busy ? '下发中…' : '下发新版本到边缘端'}</button>
        <button data-act="push" data-station="${esc(station.id)}" ${canSend ? '' : 'disabled'}
          title="重新下发工位当前上线版本（相机源、录像设置等也随这次下发同步）">重发当前上线版本</button>
      </div>
      ${needLink}
      <p class="muted">在“工艺管理／更多 → 对象与工位”发布新版本后，这里会出现提醒；下发成功后工位指针更新，边缘端按新版本重载。
        下发内容含工艺、对象映射与模型引用；模型权重由“模型管理”上传时已送到边缘端并转好 engine，这里不再单独下发模型。
        同时发一份到看板。</p>
    </section>

    <section class="detail-card"><h3>4 · 实时运行（看板画面来自这里）</h3>
      <div class="form-row">
        <button class="primary" data-act="control" data-control="start" data-station="${esc(station.id)}" ${canSend ? '' : 'disabled'}
          title="${online ? '按当前上线版本启动识别' : '先确认边缘端连通'}">启动</button>
        <button data-act="control" data-control="stop" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>停止</button>
        <button data-act="control" data-control="pause" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>暂停</button>
        <button data-act="control" data-control="resume" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>继续</button>
        <button data-act="control" data-control="reset" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>复位</button>
        <button data-act="control" data-control="skip" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>跳过</button>
        <button data-act="control" data-control="capture" data-station="${esc(station.id)}" ${station.edge && !busy ? '' : 'disabled'}>抓拍</button>
        <button data-act="live" data-station="${esc(station.id)}" ${station.edge ? '' : 'disabled'}>刷新状态</button>
      </div>
      <div id="live-line">${liveLine(station)}</div>
    </section>
  </div>`;
}

function liveLine(station) {
  const live = S.live[station.id];
  if (!station.edge) return '<p class="muted">先配置边缘端地址。</p>';
  if (!live) return '<p class="muted">还没有读取实时状态，点“刷新状态”或“启动”。</p>';
  if (live.failed) return `<p class="edge-result err">实时状态读取失败：${esc(live.failed)}</p>`;
  const parts = [`状态 ${esc(live.state || '未知')}`];
  if (live.paused) parts.push('已暂停');
  if (live.samplesPerS) parts.push(`${Number(live.samplesPerS).toFixed(1)} 采样/秒`);
  if (live.processed !== undefined) parts.push(`已处理 ${esc(live.processed)} 帧`);
  if (live.source?.state) parts.push(`视频源 ${esc(live.source.state)}`);
  const rec = live.source?.recording;
  if (rec) parts.push(rec.state === 'error' ? `录像出错 ${esc(rec.error || '')}`
    : `录像 ${esc(rec.state)} · 本机 ${esc(rec.segments ?? 0)} 段 ${esc(formatBytes(rec.bytes))}${rec.dropped ? ` · 丢帧 ${esc(rec.dropped)}` : ''}`);
  if (live.error) parts.push(`错误 ${esc(live.error)}`);
  if (live.pending) parts.push(`待补发：${esc(live.pending)}`);
  return `<p class="${live.state === 'running' ? 'edge-result ok' : 'edge-result'}">${parts.join(' · ')}（看板画面由此推流）</p>`;
}

function render() {
  const list = $('station-list');
  const detailEl = $('station-detail');
  if (!list || !detailEl) return;
  if (!S.stations.length) {
    list.innerHTML = '<p class="muted">没有工位。</p>';
    detailEl.innerHTML = '<div class="empty">还没有工位配置（backend/app/stations/）。</div>';
    return;
  }
  if (!S.stations.some(s => s.id === S.selected)) S.selected = S.stations[0].id;
  list.innerHTML = S.stations.map(listItem).join('');
  detailEl.innerHTML = detail(S.stations.find(s => s.id === S.selected));
  const panel = $('report-panel-open');
  if (panel) panel.open = S.reportOpen;
}

function field(stationId, name) {
  // 以页面上实际填写的值为准：预填的值不会进 S.form，只看缓存会误判成“没填”。
  const input = document.querySelector(`#station-detail [data-field="${name}"]`);
  const value = input ? input.value : (S.form[stationId] || {})[name];
  return String(value ?? '').trim();
}

function needOperator(stationId) {
  const by = $('push-by').value.trim();
  if (!by) { S.messages[stationId] = '请填写操作人'; render(); $('push-by').focus(); }
  return by;
}

async function act(stationId, run) {
  S.busy = stationId;
  delete S.messages[stationId];
  render();
  try {
    S.messages[stationId] = await run();
  } catch (error) {
    S.messages[stationId] = error.message;
  }
  S.busy = null;
  render();
  await refreshReport();
}

async function testEdge(stationId) {
  const url = field(stationId, 'edge');
  (S.form[stationId] ??= {}).edge = url;
  if (!url) { S.messages[stationId] = '请先填写边缘端地址，例如 http://192.168.1.20:8780'; render(); return; }
  await act(stationId, async () => {
    // 测试连接同时保存地址：保存后立即试连，地址不对就以校验错误提示。
    const saved = await api(`/api/stations/${stationId}/edge`, {url}, 'PUT');
    S.form[stationId].edge = saved.url;
    const probe = await api(`/api/stations/${stationId}/edge/test`, {url: saved.url});
    S.probe[stationId] = probe;
    await refresh();
    if (!probe.ok) throw new Error(`地址已保存，但${probe.error || '连不上边缘端'}`);
    return `地址已保存并连接成功：${saved.url}`;
  });
}

async function clearEdge(stationId) {
  await act(stationId, async () => {
    const result = await api(`/api/stations/${stationId}/edge`, undefined, 'DELETE');
    S.form[stationId].edge = result.url || '';
    delete S.probe[stationId];
    await refresh();
    return result.url ? `已清除，回退到启动参数 ${result.url}` : '已清除页面配置的地址';
  });
}

function operator() {
  return ($('push-by')?.value || '').trim() || 'PC';
}

async function importVideo(stationId, file) {
  if (!file) return;
  S.videoBusy[stationId] = true;
  S.messages[stationId] = `正在上传录像 ${file.name}…`;
  render();
  try {
    const query = `filename=${encodeURIComponent(file.name)}&by=${encodeURIComponent(operator())}`;
    const response = await fetch(`/api/stations/${encodeURIComponent(stationId)}/videos/import?${query}`, {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
    (S.form[stationId] ??= {})['src.kind'] = 'file';
    S.form[stationId]['src.video'] = data.video.sha256;
    await refresh();
    S.messages[stationId] = `已登记并选中录像：${videoName(data.video)}，点击“保存相机源”即可同步到看板`;
  } catch (error) {
    S.messages[stationId] = `录像上传失败：${error.message}`;
  } finally {
    delete S.videoBusy[stationId];
    render();
  }
}

async function linkVideo(stationId) {
  const path = (field(stationId, 'src.path') || '').trim();
  if (!path) {
    S.messages[stationId] = '请先填写本机录像路径，例如 D:\\录像\\测试.mkv';
    render();
    return;
  }
  S.videoBusy[stationId] = true;
  S.messages[stationId] = '正在登记本机录像…';
  render();
  try {
    const data = await api(`/api/stations/${encodeURIComponent(stationId)}/videos/link`, {path, by: operator()});
    (S.form[stationId] ??= {})['src.kind'] = 'file';
    S.form[stationId]['src.video'] = data.video.sha256;
    await refresh();
    S.messages[stationId] = `已登记并选中录像：${videoName(data.video)}，点击“保存相机源”即可同步到看板`;
  } catch (error) {
    S.messages[stationId] = `录像登记失败：${error.message}`;
  } finally {
    delete S.videoBusy[stationId];
    render();
  }
}

async function saveSource(stationId) {
  const kind = field(stationId, 'src.kind') || 'rtsp';
  const source = {kind};
  // 空输入不写进配置：边缘端对这些字段的语义是“不给就用相机默认值”。
  const optional = key => {
    const raw = field(stationId, `src.${key}`);
    const value = Number(raw);
    return raw === '' || !Number.isFinite(value) ? null : value;
  };
  if (kind === 'file') {
    source.video = field(stationId, 'src.video');
    source.loop = true;
    if (!source.video) { S.messages[stationId] = '请先选择一段录像'; render(); return; }
  } else if (kind === 'mvs') {
    const serial = field(stationId, 'src.serial');
    if (serial) source.serial = serial;
    for (const key of ['width', 'height']) {
      const value = optional(key);
      if (Number.isInteger(value) && value > 0) source[key] = value;
    }
    const fps = optional('fps');
    if (fps !== null && fps > 0) source.fps = fps;
    const exposureUs = optional('exposureUs');
    if (exposureUs !== null && exposureUs > 0) source.exposureUs = exposureUs;
    const gain = optional('gain');
    if (gain !== null && gain >= 0) source.gain = gain;
    source.exposureAuto = field(stationId, 'src.exposureAuto') || 'continuous';
    source.gainAuto = field(stationId, 'src.gainAuto') || 'continuous';
  } else if (kind === 'usb') {
    const device = field(stationId, 'src.device');
    if (!device) { S.messages[stationId] = '请填写 USB 相机设备，例如 0 或 /dev/video0'; render(); return; }
    source.device = /^\d+$/.test(device) ? Number(device) : device;
    for (const key of ['width', 'height', 'fps']) {
      const value = optional(key);
      if (Number.isInteger(value) && value > 0) source[key] = value;
    }
    const fourcc = field(stationId, 'src.fourcc');
    if (fourcc) source.fourcc = fourcc;
  } else {
    source.url = field(stationId, 'src.url');
    for (const key of ['credentials', 'transport', 'decoder', 'codec']) {
      const value = field(stationId, `src.${key}`);
      if (value) source[key] = value;
    }
    if (!source.url) { S.messages[stationId] = '请填写 RTSP 地址，例如 rtsp://{user}:{password}@192.168.1.20:554/…'; render(); return; }
  }
  const station = S.stations.find(s => s.id === stationId);
  const by = ($('push-by')?.value || '').trim();
  await act(stationId, async () => {
    const result = await api(`/api/stations/${stationId}/source`, source, 'PUT');
    S.form[stationId] = {...S.form[stationId], 'src.kind': result.source.kind};
    await refresh();
    const savedNote = result.errors?.length ? `相机源已保存，但工位仍有配置问题：${result.errors.join('；')}` : '相机源已保存';
    if (kind !== 'file') return `${savedNote}，到第 3 步“下发新版本／重发当前上线版本”后同步到看板与边缘端`;
    if (!station?.edge) return `${savedNote}；未配置边缘端地址，无法自动下发到看板`;
    if (!by) return `${savedNote}；请填写操作人后到第 3 步下发版本，同步到看板与边缘端`;
    try {
      const pushed = await api(`/api/stations/${stationId}/push`, {by, note: $('push-note').value.trim()});
      await refresh();
      const board = pushed.boardError ? `看板未下发：${pushed.boardError}` : pushed.board ? '已同步看板' : '未配置看板地址';
      return `${savedNote}并已下发：${board}`;
    } catch (error) {
      await refresh();
      return `${savedNote}；下发未完成：${error.message}`;
    }
  });
}

async function saveRecording(stationId) {
  const station = S.stations.find(s => s.id === stationId);
  const choice = recordingChoice(station);
  let body;
  try {
    body = recordingFromForm(choice, recordingDraft(station) || {}, S.recording.presets);
  } catch (error) { S.messages[stationId] = error.message; render(); return; }
  S.recordingOpen = true;
  await act(stationId, async () => {
    const result = await api(`/api/stations/${stationId}/recording`, body, 'PUT');
    delete S.form[stationId]['rec.choice'];
    for (const k of REC_FIELDS) delete S.form[stationId][`rec.${k}`];
    await refresh();
    return result.errors?.length ? `录像设置已保存，但工位仍有配置问题：${result.errors.join('；')}`
      : '已保存录像设置，到第 3 步下发版本后发到边缘端生效';
  });
}

async function push(stationId, target) {
  const station = S.stations.find(s => s.id === stationId);
  if (!linked(station)) {
    S.messages[stationId] = '先在第 1 步“测试连接”确认边缘端可达，再下发版本';
    render();
    return;
  }
  const by = needOperator(stationId);
  if (!by) return;
  await act(stationId, async () => {
    const body = {by, note: $('push-note').value.trim()};
    if (target) body.target = target;
    const result = await api(`/api/stations/${stationId}/push`, body);
    await refresh();
    const board = result.boardError ? `看板未下发：${result.boardError}`
      : result.board ? '已同步看板' : '未配置看板地址，只发到边缘端';
    return `已下发 工艺 v${result.pushed.recipe.version} · 工位绑定 v${result.pushed.binding.version}；${board}`;
  });
}

async function loadLive(stationId) {
  if (!stationId) return;
  try {
    S.live[stationId] = await api(`/api/stations/${stationId}/live`);
  } catch (error) {
    S.live[stationId] = {failed: error.message};
  }
  paintLive(stationId);
}

// 只换状态那一行：轮询时不动输入框，免得正在填的内容被打断。
function paintLive(stationId) {
  const box = $('live-line');
  const station = S.stations.find(s => s.id === stationId);
  if (box && station && S.selected === stationId) box.innerHTML = liveLine(station);
}

async function control(stationId, action) {
  const by = $('push-by').value.trim() || 'PC';
  await act(stationId, async () => {
    const result = await api(`/api/stations/${stationId}/control`, {action, by});
    S.live[stationId] = result.live || {};
    if (result.pending) {
      const label = action === 'start' ? '启动' : '停止';
      return `已记录${label}意图，边缘端当前不可用（${result.error}）；恢复后会自动${label}`;
    }
    return `已下发：${action}（当前状态 ${result.live?.state || '未知'}）`;
  });
  loadLive(stationId);
}
