// Arithmetic behind the report pages: axis ticks, robust ranges, histograms, and how one cycle is laid out.
// No React and no judging: results and reasons come from the records as they are.
import {OUTCOME_FIELD} from './api.js';

export function quantile(sorted, q) {
  if (!sorted.length) return null;
  const pos = (sorted.length - 1) * q, low = Math.floor(pos), high = Math.min(low + 1, sorted.length - 1);
  return sorted[low] + (sorted[high] - sorted[low]) * (pos - low);
}

export function spread(values) {
  const v = [...values].sort((a, b) => a - b);
  return {n: v.length, min: v[0] ?? null, median: quantile(v, 0.5), p90: quantile(v, 0.9), max: v.at(-1) ?? null};
}

// Smallest 1/2/5 × 10^k step giving at most `count` intervals; whole numbers only when `integer`.
export function niceStep(range, count = 4, integer = false) {
  const raw = Math.max(range, 1e-9) / count, p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map(m => m * p).find(s => s >= raw * (1 - 1e-9));
  return integer ? Math.max(1, Math.round(step)) : step;
}

// Ticks from 0 to the first step at or above `max`; counts never get fractional (and so repeated) labels.
export function ticksTo(max, count = 4, integer = false) {
  const step = niceStep(max > 0 ? max : 1, count, integer), n = Math.max(1, Math.ceil(max / step - 1e-9));
  return Array.from({length: n + 1}, (_, i) => +(i * step).toFixed(6));
}

const TIME_STEPS = [1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600];
export function timeStep(range, count) {
  return TIME_STEPS.find(s => range / s <= count) || Math.ceil(range / count / 3600) * 3600;
}
// Ticks on whole minutes / half minutes around [lo, hi]; the ends contain the range.
export function timeTicks(lo, hi, count = 6) {
  const step = timeStep(Math.max(hi - lo, 1), count), out = [];
  for (let t = Math.floor(lo / step) * step; ; t += step) { out.push(t); if (t >= hi && out.length > 1) return out; }
}

// Range that most values fall in (3 × IQR beyond the quartiles, never past the data): one stray value must not
// squash the rest. Callers mark what lies outside. Under 8 values nothing counts as stray.
export function robustRange(values) {
  const v = [...values].sort((a, b) => a - b);
  if (!v.length) return [0, 1];
  if (v.length < 8) return [v[0], v.at(-1)];
  const q1 = quantile(v, 0.25), q3 = quantile(v, 0.75), reach = Math.max(3 * (q3 - q1), 0.05 * q3, 1);
  const inside = v.filter(x => x >= q1 - reach && x <= q3 + reach);
  return [inside[0], inside.at(-1)];
}

// Cycle durations in shared bins, qualified cycles apart from the rest. Values outside the robust range are
// counted in `short` / `long`, not dropped.
export function durationHistogram(points, bins = 24) {
  const [lo, hi] = robustRange(points.map(p => p.durationS));
  const step = timeStep(Math.max(hi - lo, 1), bins), start = Math.floor(lo / step) * step;
  const count = Math.floor((hi - start) / step) + 1;
  const group = () => ({bins: Array.from({length: count}, (_, i) =>
    ({from: start + i * step, to: start + (i + 1) * step, ok: 0, review: 0, ng: 0, n: 0})), short: [], long: []});
  const out = {start, step, end: start + count * step, ok: group(), other: group()};
  for (const p of points) {
    const g = p.effective === 'ok' ? out.ok : out.other;
    if (p.durationS < lo) g.short.push(p.durationS);
    else if (p.durationS > hi) g.long.push(p.durationS);
    else { const b = g.bins[Math.floor((p.durationS - start) / step)]; b[p.effective]++; b.n++; }
  }
  return out;
}

// Right end of the step-duration axis: each step may use its own usual reach, standards always fit.
export function spreadLimit(rows) {
  return Math.max(1, ...rows.map(r => Math.max(Math.min(r.max, r.p90 + 1.5 * (r.p90 - r.p10)), r.standardS || 0)));
}

// The stretch worth drawing: without the empty lead-in (at least a week of columns stays), latest part of a very long one.
export function trimTrend(trend, max = 120, least = 7) {
  const last = trend.findLastIndex(d => d.cycles);
  if (last >= 0 && last < trend.length - max) {   // nothing recent: draw the latest stretch that has cycles
    const rows = trend.slice(Math.max(0, last + 1 - max), last + 1);
    return {rows, note: `只画 ${rows[0].bucket} 至 ${rows.at(-1).bucket}，之后没有轮记录`};
  }
  const first = Math.max(0, trend.findIndex(d => d.cycles)), from = Math.max(0, Math.min(first, trend.length - least), trend.length - max);
  return {rows: trend.slice(from), note: !from ? null : from > first ? `只画最近 ${max} 个时段，更早的在数据表里` : '更早的时段没有轮记录'};
}

// Runs of consecutive buckets that have a rate; an empty bucket breaks the line.
export function rateRuns(trend) {
  const runs = [];
  trend.forEach((d, i) => {
    if (d.compliance === null || d.compliance === undefined) return;
    if (runs.length && runs.at(-1).at(-1) === i - 1) runs.at(-1).push(i); else runs.push([i]);
  });
  return runs;
}

// "2026-12-24 11:00" → "11时" when all buckets are on one day, else "12-24 11时"; "2026-12-24" → "12-24".
export function bucketLabel(bucket, all = []) {
  const [day, rest] = bucket.split(/ (.*)/), short = day.slice(5);
  if (!rest) return short;
  const part = rest.replace(/^0?(\d+):00$/, '$1时');
  return all.length && all.every(d => d.bucket.startsWith(day)) ? part : `${short} ${part}`;
}

const matches = (issue, step) => issue.label === step.check &&
  (!step.target || !issue.target_id || issue.target_id === step.target);
function countMessages(messages) {
  const seen = new Map();
  messages.forEach(m => seen.set(m, (seen.get(m) || 0) + 1));
  return [...seen].map(([text, times]) => ({text, times}));
}

// Why a step is not done: the record's own reason, then the kernel's issues for it, then what its status means.
export function stepReasons(cycle, step) {
  if (step.outcome === 'done') return [];
  const unseen = step.outcome === 'uncertain';   // the kernel lists unseen steps as missing too
  const issues = cycle.issues.filter(i => matches(i, step) && !(unseen && i.type === 'missing_step')).map(i => i.message);
  const found = countMessages(issues.filter(Boolean));
  if (step.reason && !found.some(f => f.text === step.reason)) found.unshift({text: step.reason, times: 1});
  if (found.length) return found;
  const fallback = unseen ? '没有看清这一步，需要人工确认' : {missing: '本轮结束时没有观察到这一步',
    partial: '做了一部分，没有做完'}[step.status];
  return fallback ? [{text: fallback, times: 1}] : [];
}

// Issues that no listed step explains (for example a finished step done out of order).
export function looseIssues(cycle) {
  const open = cycle.steps.filter(s => s.outcome !== 'done');
  const seen = new Map();
  cycle.issues.filter(i => !open.some(s => matches(i, s))).forEach(i => {
    const key = `${i.type}|${i.message}`;
    seen.set(key, {type: i.type, message: i.message, times: (seen.get(key)?.times || 0) + 1});
  });
  return [...seen.values()];
}

// Steps in recipe order with each run of finished ones folded together: [{done: [...]}, {step}, …].
export function pathGroups(steps) {
  const out = [];
  for (const step of steps) {
    if (step.outcome !== 'done') out.push({step});
    else if (out.at(-1)?.done) out.at(-1).done.push(step);
    else out.push({done: [step]});
  }
  return out;
}

// Steps to blame for a different order: the fewest whose removal leaves the rest in recipe order. One early step
// marks itself, not everything it overtook. ranks: recipe positions in the order things happened → indexes.
export function outOfPlace(ranks) {
  const length = [], before = [];
  ranks.forEach((r, i) => {
    length[i] = 1; before[i] = -1;
    for (let j = 0; j < i; j++) if (ranks[j] < r && length[j] + 1 > length[i]) { length[i] = length[j] + 1; before[i] = j; }
  });
  const kept = new Set();
  for (let i = length.indexOf(Math.max(0, ...length)); i >= 0; i = before[i]) kept.add(i);
  return ranks.map((_, i) => i).filter(i => !kept.has(i));
}

export const fieldOf = step => OUTCOME_FIELD[step.outcome] || 'todo';
export function outcomeCounts(steps) {
  const n = {done: 0, failed: 0, confirm: 0, todo: 0};
  steps.forEach(s => n[fieldOf(s)]++);
  return n;
}
