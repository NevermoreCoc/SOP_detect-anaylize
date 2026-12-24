// Data access and formatting for the operations board. Every number comes from /api/board; nothing is judged here.

export async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: options.body ? {'Content-Type': 'application/json'} : {},
    ...options, body: options.body ? JSON.stringify(options.body) : undefined,
  }).catch(() => { throw new Error('连不上看板服务'); });   // the browser's own text is English
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
  return data;
}

export const SOURCE_NAMES = {live: '实时', replay: '录像回放'};
export const RESULT_NAMES = {ok: '合格', ng: '不合格', review: '待复核'};
export const END_NAMES = {complete: '全部完成', idle_timeout: '空闲超时', max_duration: '超过最长时长', manual: '手动结束',
  window_end: '录像结束', source_lost: '视频中断'};
export const ISSUE_NAMES = {missing_step: '漏步', wrong_order: '顺序错误', repeated_step: '重复', incomplete_requirement: '未做全',
  measurement_mismatch: '测量不符', too_short: '用时过短', timeout: '用时过长'};
export const STEP_STATES = {done: '已完成', active: '进行中', review: '待复核', manual: '待人工确认', candidate: '候选（未确认）',
  idle: '未开始', unsupported: '不可识别'};

export function stepKey(step) { return step.target ? `${step.check}@${step.target}` : step.check; }

// 工程端与看板分开部署：跳转和回放链接都指向 PC，默认按当前访问主机推导 :8767。
let pcBase = '';
export function setPcBase(url) { pcBase = String(url || '').replace(/\/+$/, ''); }
export function pcBaseUrl() {
  return pcBase || `${location.protocol}//${location.hostname}:8767`;
}

export function keyframeUrl(cycle, key) {
  const k = cycle.keyframes?.[key];
  if (!k) return null;
  if (k.file) return `/api/board/stations/${cycle.station}/cycles/${cycle.id}/keyframes/${encodeURIComponent(k.file)}`;
  if (k.run) return `${pcBaseUrl()}/api/runs/${k.run}/keyframes/${encodeURIComponent(k.observation)}.jpg`;
  return null;
}

export function replayUrl(cycle, t) {
  if (!cycle.runId) return null;
  return `${pcBaseUrl()}/index.html#runs/${encodeURIComponent(cycle.runId)}${Number.isFinite(t) ? `/${t.toFixed(1)}` : ''}`;
}

// Shop-floor step states (board.explain): candidate evidence is not something an operator acts on.
export const FIELD_NAMES = {todo: '待执行', active: '进行中', done: '已完成', failed: '未完成', confirm: '需确认'};
// Older cycle records have no field state; derive it from the outcome.
export const OUTCOME_FIELD = {done: 'done', failed: 'failed', uncertain: 'confirm', other: 'todo'};
export function progressText(p) { return p ? `观察进度 ${p[0]}/${p[1]}` : ''; }

export const pct = v => (v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)}%`);
export function secs(v) {
  if (v === null || v === undefined) return '—';
  if (v < 59.95) return `${v.toFixed(1)} 秒`;
  const whole = Math.round(v), m = Math.floor(whole / 60), s = whole % 60;   // round first: never "1 分 60 秒"
  return `${m} 分 ${String(s).padStart(2, '0')} 秒`;
}
export function mmss(v) {
  if (v === null || v === undefined) return '—';
  const whole = Math.round(v), m = Math.floor(whole / 60), s = whole % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}
export function clock(iso) {
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

// Wall-clock time of day in seconds; the date is added when it is not today.
export function timeOf(ms, now = Date.now()) {
  if (!Number.isFinite(ms)) return '—';
  const d = new Date(ms), two = v => String(v).padStart(2, '0');
  const time = `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
  return d.toDateString() === new Date(now).toDateString() ? time : `${d.getMonth() + 1}/${d.getDate()} ${time}`;
}

// Time range presets → ISO start (inclusive) / end (exclusive), local time.
export const RANGES = {today: '今天', d7: '近 7 天', d30: '近 30 天', all: '全部'};
export function rangeBounds(range) {
  if (range === 'all') return {};
  const start = new Date(); start.setHours(0, 0, 0, 0);
  if (range === 'd7') start.setDate(start.getDate() - 6);
  if (range === 'd30') start.setDate(start.getDate() - 29);
  return {start: start.toISOString()};
}

export function query(params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : '';
}
