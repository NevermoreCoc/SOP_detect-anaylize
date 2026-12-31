// Overview page without React: which part of the trend to draw, chart scales, what a station card says, and the
// reminders derived from polling when there are too many stations for one event stream each.
import {END_NAMES, ISSUE_NAMES, secs} from './api.js';
import {activityOf, currentCycle, fieldOf, issueKey, issueOf, lastSeenAt, linkOf, newestCycle, problemSteps,
  standingIssues} from './live_model.js';

// Each event stream holds a connection and browsers allow 6 per host over HTTP/1.1, shared by every tab
// (a station page needs two: events and video). Past this many stations the overview only polls.
export const MAX_STREAMS = 2;

// trend ---------------------------------------------------------------------

const MIN_BUCKETS = 7, MAX_BUCKETS = {hour: 24, day: 45};

export function bucketLabel(bucket) {
  const m = /^\d{4}-(\d{2})-(\d{2})(?: (\d{2}):00)?$/.exec(bucket || '');
  if (!m) return bucket || '';
  return m[3] ? `${Number(m[3])} 时` : `${Number(m[1])}/${Number(m[2])}`;
}

// The stretch worth drawing: the empty lead-in is dropped, a long range keeps its latest part. `note` says so.
export function windowTrend(trend, bucket = 'day') {
  const unit = bucket === 'hour' ? '小时' : '天', max = MAX_BUCKETS[bucket] || MAX_BUCKETS.day;
  if (trend.length > max) {
    const last = trend.findLastIndex(t => t.cycles);
    if (last >= 0 && last < trend.length - max) {   // nothing recent: draw the latest stretch that has cycles
      const rows = trend.slice(Math.max(0, last + 1 - max), last + 1);
      return {rows, note: `只画 ${rows[0].bucket} 至 ${rows.at(-1).bucket}，之后没有轮`};
    }
    return {rows: trend.slice(-max), note: `只画最近 ${max} ${unit}`};
  }
  const first = trend.findIndex(t => t.cycles);
  if (first < 0) return {rows: [], note: null};
  const from = Math.max(0, Math.min(first, trend.length - MIN_BUCKETS));
  return {rows: trend.slice(from), note: from ? `${bucketLabel(trend[from].bucket)} 之前没有轮` : null};
}

// A station's trend on the same buckets as the main chart, so rows of small charts can be compared.
export function alignTrend(rows, trend) {
  const known = new Map(trend.map(t => [t.bucket, t]));
  return rows.map(r => known.get(r.bucket) || {bucket: r.bucket, cycles: 0, ok: 0, ng: 0, pending: 0, compliance: null});
}

// Runs of consecutive values as [index, value]; a missing value breaks the line.
export function segments(values) {
  const out = [];
  values.forEach((v, i) => {
    if (v === null || v === undefined) return;
    if (i && out.length && out[out.length - 1].at(-1)[0] === i - 1) out[out.length - 1].push([i, v]);
    else out.push([[i, v]]);
  });
  return out;
}

// Axis top for counts: round, and with a whole number half way up.
export function countTop(v) {
  if (v <= 2) return 2;
  const p = 10 ** Math.floor(Math.log10(v));
  return (p < 10 ? [2, 4, 6, 8, 10] : [1, 2, 3, 4, 5, 6, 8, 10]).map(m => m * p).find(m => m >= v);
}
// Axis top for durations in seconds: whole minutes (whole 10 s under a minute), divisible by two.
export function secondsTop(v) {
  const step = v <= 60 ? 20 : v <= 600 ? 120 : 600;
  return Math.max(step, Math.ceil(v / step) * step);
}

// Draw every n-th axis label so that labels of `room` px never touch.
export function labelEvery(count, width, room = 52) {
  return Math.max(1, Math.ceil(count / Math.max(1, Math.floor(width / room))));
}

// Columns for `count` station cards and how many of them the closing 添加工位 tile spans, so no row ends in a hole.
// One column fewer than fits is taken when that leaves the last row fuller.
export function cardColumns(count, width, room = 330, gap = 16) {
  const fit = Math.max(1, Math.floor((width + gap) / (room + gap)));
  const plans = [fit, fit - 1].filter((c, i) => c > (i ? 2 : 0)).map(c => {
    const cols = Math.min(c, count), rest = count % cols;
    return {cols, span: rest ? cols - rest : cols, rows: Math.ceil(count / cols)};
  });
  return plans.reduce((a, b) => (b.rows === a.rows && b.span < a.span ? b : a));
}

// station card --------------------------------------------------------------

const STOPPED = {error: '识别出错', loading: '正在加载模型', starting: '识别启动中', connecting: '识别启动中'};

// Everything a card shows about "now". `stream`: {pushed, closed, connected} of the station's event stream, if any.
export function cardView({station, live, stream = {}, polledAt, error, now, every}) {
  const status = live || {state: 'stopped'};
  const link = linkOf({status, polledAt, error, now, every});
  const {snapshot, running} = currentCycle({status, polledAt, link, pushed: stream.pushed, connected: stream.connected,
    closed: stream.closed, now});
  const activity = activityOf(status), nodes = snapshot?.nodes || [];
  const names = new Map(nodes.map(n => [n.check, n.name]));
  const active = nodes.filter(n => fieldOf(n) === 'active').map(n => n.name);
  const next = (snapshot?.next || []).map(n => names.get(n.check) || n.check);
  const seenAt = lastSeenAt(link, status, polledAt);
  const cycle = (status.lastStatus || status).cycle;
  const base = {link, activity, running, nodes, seenAt, done: nodes.filter(n => fieldOf(n) === 'done').length,
    elapsedS: running && snapshot && Number.isFinite(cycle?.start) && snapshot.t >= cycle.start ? snapshot.t - cycle.start : null,
    issues: standingIssues(snapshot)};
  const say = (tone, badge, title, sub = null) => ({...base, tone, badge, title, sub});
  if (link === 'offline') return say('off', '状态未知', '看板服务已断开', '连上后自动更新');
  if (link === 'lost') return say('danger', 'Orin 断连', 'Orin 数据已中断', '恢复上报后自动更新');
  if (link === 'waiting') {
    return station.registered ? say('off', '待 PC 下发', '还不能识别', '在 PC 工程端把这个工位下发到 Orin 后开始') :
      say('off', '未连接', '等待 Orin 上报');
  }
  if (activity === 'error') return say('danger', '识别出错', '识别出错', status.error || null);
  if (activity === 'paused') return say('warn', '已暂停', '识别已暂停', '暂停期间的操作不会被识别');
  if (activity === 'camera') return say('danger', '相机中断', '相机画面中断', status.source?.error || '现在的操作不会被识别');
  if (activity !== 'running') return say('off', STOPPED[activity] || '未识别', STOPPED[activity] || '识别未运行');
  if (!running) return say('ok', '识别中', '等待下一轮', '识别到第一个工步后自动开始');
  const step = active.length ? active : next;
  const text = !step.length ? '本轮进行中' : step.length > 2 ? `${step.slice(0, 2).join('、')} 等 ${step.length} 步` : step.join('、');
  return {...say(base.issues.length ? 'warn' : 'ok', base.issues.length ? '本轮有异常' : '识别中', text,
    base.issues[0]?.message || null), stepKind: active.length ? '正在做' : step.length ? '接下来' : null};
}

// reminders -----------------------------------------------------------------

const issueText = i => `${ISSUE_NAMES[i.kind] || '提醒'}${i.message ? `：${i.message}` : ''}`;
const closedText = c => {
  const steps = problemSteps(c).map(p => p.name).join('、');
  return `本轮结束，用时 ${secs(c.durationS)}，${END_NAMES[c.endReason] || c.endReason}${steps ? `。问题步骤：${steps}` : ''}`;
};

// One reminder for a live event, or null. `once` names what it is about, so the event and the poll tell it only once.
export function reminderOf(event) {
  const issue = issueOf(event);
  if (issue) return {kind: 'issue', text: issueText(issue), once: `issue ${issueKey(issue)}`};
  if (event.type === 'camera_lost') return {kind: 'issue', text: '相机画面中断，现在的操作不会被识别'};
  return event.type === 'cycle_closed' ? {kind: event.result, text: closedText(event), cycle: event.id, once: `cycle ${event.id}`} : null;
}

// Reminders between two polls of the same station: newly standing issues, a lost camera, and a cycle that finished
// (also while Orin was out of contact).
export function remindersBetween(before, after) {
  if (!before || !after) return [];
  const lastOf = s => s.lastCycle || s.lastStatus?.lastCycle || null, last = lastOf(after), out = [];
  const knew = before.state !== 'disconnected' || Boolean(before.lastStatus);   // else: this page has no earlier state
  if (knew && last?.id && last.id !== lastOf(before)?.id && newestCycle(lastOf(before), last) === last) {
    out.push(reminderOf({type: 'cycle_closed', ...last}));
  }
  if (activityOf(after) === 'camera' && activityOf(before) !== 'camera') out.push(reminderOf({type: 'camera_lost'}));
  const running = s => (s.cycle?.state === 'running' ? s.cycle : null), a = running(before), b = running(after);
  const known = new Set(b && a?.start === b.start ? standingIssues(a.snapshot).map(issueKey) : []);
  const fresh = standingIssues(b?.snapshot).filter(i => !known.has(issueKey(i)));
  return [...fresh.map(i => reminderOf({type: 'issue', issue: i.kind, label: i.label, target_id: i.target, message: i.message})), ...out];
}

// Reminders not told before; `told` (a Set) is updated. A new cycle may repeat an issue: forget the old cycle's first.
export function untold(told, reminders) {
  return reminders.filter(r => !r.once || (!told.has(r.once) && told.add(r.once)));
}
export function forgetIssues(told) {
  for (const key of told) if (key.startsWith('issue ')) told.delete(key);
}
