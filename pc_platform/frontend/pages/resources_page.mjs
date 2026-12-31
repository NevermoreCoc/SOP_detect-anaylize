// 设备管理：把边缘端、视频源两块放在一页，用步骤页签切换，共用顶部统计与边缘端上下文（模型管理已独立成页）。
// 两个面板仍由各自页面模块渲染；本模块只负责统一外壳、页签、统计与跨面板快捷动作（如从边缘端直接上传模型）。
const $ = id => document.getElementById(id);
const TABS = ['videos', 'edges'];
const S = {ctx: null, tab: 'videos', built: false, modules: {}, statsBusy: false};

async function api(path) {
  const response = await fetch(path);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
  return data;
}

export async function open(ctx = {}, options = {}) {
  S.ctx = ctx;
  if (!S.built) { build(); S.built = true; }
  const tab = TABS.includes(options.tab) ? options.tab : (TABS.includes(S.tab) ? S.tab : 'videos');
  await show(tab, options);
  await refreshStats();
}

// 切换工艺或发布后，统计一起更新。
export async function reload() {
  await refreshStats();
}

function build() {
  const root = $('resources');
  root.addEventListener('click', event => {
    const target = event.target.closest('[data-resource-tab]');
    if (!target || !root.contains(target)) return;
    const tab = target.dataset.resourceTab;
    if (TABS.includes(tab)) show(tab);
  });
  document.addEventListener('sop:resources-changed', () => { refreshStats(); });
}

async function show(tab, options = {}) {
  S.tab = tab;
  $('resources').querySelectorAll('[data-resource-tab]').forEach(button => {
    const active = button.dataset.resourceTab === tab;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  });
  for (const name of TABS) {
    const pane = $(name);
    if (pane) pane.hidden = name !== tab;
  }
  if (tab === 'edges') {
    S.modules.edges ??= await import('./edge_page.mjs');
    // 从边缘端卡片点“上传模型”：跳到独立的“模型管理”页并预选这台边缘端。
    await S.modules.edges.open({uploadModel: url => S.ctx?.goto?.('models', {uploadEdge: url})});
  } else if (tab === 'videos') {
    S.modules.videos ??= await import('./video_page.mjs');
    await S.modules.videos.open();
  }
  history.replaceState(null, '', `#resources/${tab}`);
  paintCounts();
}

async function refreshStats() {
  if (S.statsBusy) return;
  S.statsBusy = true;
  try {
    const [edges, cameras] = await Promise.all([
      api('/api/edges').catch(() => ({edges: []})),
      api('/api/cameras').catch(() => ({cameras: []})),
    ]);
    S.stats = {
      edges: (edges.edges || []).length,
      configured: (edges.edges || []).filter(edge => edge.url).length,
      videos: (cameras.cameras || []).length,
    };
    paintStats();
  } finally {
    S.statsBusy = false;
  }
}

function paintStats() {
  const box = $('resource-stats');
  if (!box || !S.stats) return;
  const stats = S.stats;
  box.innerHTML = `
    <button type="button" class="resource-stat" data-resource-tab="videos">
      <span class="stat-label">视频源</span><strong>${stats.videos}</strong><small>路 · 支持测试与预览</small></button>
    <button type="button" class="resource-stat" data-resource-tab="edges">
      <span class="stat-label">边缘端</span><strong>${stats.edges}</strong><small>台 · ${stats.configured} 台已配地址</small></button>`;
  box.querySelectorAll('.resource-stat').forEach(button => {
    button.classList.toggle('active', button.dataset.resourceTab === S.tab);
  });
  paintCounts();
}

function paintCounts() {
  const stats = S.stats;
  if (!stats) return;
  $('resources').querySelectorAll('[data-count]').forEach(span => {
    const key = span.dataset.count;
    if (key in stats) span.textContent = String(stats[key]);
  });
  $('resources').querySelectorAll('.resource-stat').forEach(button => {
    button.classList.toggle('active', button.dataset.resourceTab === S.tab);
  });
}
