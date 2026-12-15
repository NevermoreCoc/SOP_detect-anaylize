// Pure helpers for the replay page: why a run got its verdict, where to jump, which keys do what.
// No DOM here, so it can be tested with `node --test`. Everything is read from the kernel's judgment.

export const SPEEDS = [0.25, 0.5, 1, 1.5, 2, 4];
export const FRAME_S = 0.1;
const EPS = 1e-6;

// Observation decisions worth a pop-up while playing, and how loud.
export const ALERT_DECISIONS = {wrong_order: 'error', review: 'warn', unbound_target: 'warn', rework: 'info'};
const ALERT_TEXT = {wrong_order: '顺序异常', review: '待复核', unbound_target: '目标未绑定', rework: '返工'};
const SEVERITY_RANK = {error: 0, warn: 1, info: 2};
const ISSUE = {
  wrong_order: ['error', '顺序异常'], measurement_mismatch: ['error', '测量不符'], repeated_step: ['error', '步骤重复'],
  incomplete_requirement: ['warn', '未完成'], missing_step: ['warn', '未完成'],
};

export function nodeIndex(nodes, check, target = null) {
  if (!check) return null;
  const exact = nodes.findIndex(n => n.check === check && target != null && n.target === target);
  if (exact >= 0) return exact;
  const first = nodes.findIndex(n => n.check === check);
  return first >= 0 ? first : null;
}

// Why a node that the kernel did not complete is not done, in plain words.
export function notDoneReason(node) {
  const state = node.final?.state;
  const reasons = node.final?.kernelStatus?.reasons || [];
  const n = node.observations?.length || 0;
  if (reasons.length) return reasons.map(r => r.split('：').at(-1)).join('；');
  if (state === 'candidate') return `只有候选证据（${n} 段），不作为完成依据，可人工确认`;
  if (state === 'manual') return '该工步只认人工确认，尚未确认';
  if (state === 'unsupported') return '工艺未配置识别方式，需人工确认';
  if (state === 'review') return '证据不足，需要复核';
  return '本轮没有检测到该工步';
}

function firstStart(node, obs) {
  const starts = (node?.observations || []).map(id => obs[id]?.start_s).filter(t => t != null);
  return starts.length ? Math.min(...starts) : null;
}

const sum = intervals => intervals.reduce((s, x) => s + Math.max(0, x.end_s - x.start_s), 0);

// The verdict explained: one entry per kernel issue, review, rework and the unobserved time, worst first.
export function findings(judgment) {
  const nodes = judgment.nodes || [];
  const obs = Object.fromEntries((judgment.observations || []).map(o => [o.id, o]));
  const out = [];
  const seen = new Set();
  for (const issue of judgment.issues || []) {
    const [severity, tag] = ISSUE[issue.type] || ['warn', '问题'];
    const node = nodeIndex(nodes, issue.label, issue.target_id);
    if (issue.type === 'missing_step' || issue.type === 'incomplete_requirement') {
      // One line per node: the kernel lists a missing check once even when several nodes show it.
      const indexes = nodes.map((n, i) => i).filter(i => nodes[i].check === issue.label && nodes[i].final?.state !== 'done');
      for (const i of indexes.length ? indexes : [node]) {
        if (i === null || seen.has(`missing:${i}`)) continue;
        seen.add(`missing:${i}`);
        out.push({severity, kind: issue.type, tag, title: nodes[i].name, text: notDoneReason(nodes[i]),
          node: i, t: firstStart(nodes[i], obs)});
      }
      continue;
    }
    out.push({severity, kind: issue.type, tag, title: node !== null ? nodes[node].name : '整轮',
      text: issue.message || '', node, t: issue.start_s ?? null});
  }
  for (const [i, n] of nodes.entries()) {
    if (n.final?.state === 'review' && !seen.has(`missing:${i}`)) {
      out.push({severity: 'warn', kind: 'review', tag: '待复核', title: n.name, text: notDoneReason(n), node: i, t: firstStart(n, obs)});
    }
  }
  for (const r of judgment.rework || []) {
    out.push({severity: 'info', kind: 'rework', tag: '返工', title: nodes[nodeIndex(nodes, r.label, r.target_id)]?.name || r.label,
      text: r.message || r.reason || '', node: nodeIndex(nodes, r.label, r.target_id), t: r.start_s ?? null});
  }
  const uncovered = (judgment.uncertain || []).filter(u => u.reason === '未覆盖的时间段');
  if (uncovered.length) {
    out.push({severity: 'info', kind: 'uncovered', tag: '未覆盖', title: '没有任何证据的时段',
      text: `共 ${uncovered.length} 段、${sum(uncovered).toFixed(1)} 秒，这些时间里发生的操作无法判断`, node: null, t: uncovered[0].start_s});
  }
  return out.sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] || (a.t ?? Infinity) - (b.t ?? Infinity));
}

// A one-line summary such as "3 个工步未完成 · 1 处顺序异常".
export function summarize(list) {
  const counts = new Map();
  for (const f of list) counts.set(f.tag, (counts.get(f.tag) || 0) + 1);
  const unit = tag => (tag === '未完成' || tag === '待复核' ? '个工步' : tag === '未覆盖' ? '类时段' : '处');
  return [...counts].map(([tag, n]) => (tag === '未覆盖' ? '有未覆盖时段' : `${n} ${unit(tag)}${tag}`)).join(' · ');
}

// Observations that start in (from, to]: what a forward playback just ran into.
export function alertsBetween(observations, from, to) {
  if (!(to > from) || to - from > 2) return [];
  return observations
    .filter(o => ALERT_DECISIONS[o.decision] && o.start_s > from + EPS && o.start_s <= to + EPS)
    .map(o => ({id: o.id, severity: ALERT_DECISIONS[o.decision], tag: ALERT_TEXT[o.decision], text: o.message || '', t: o.start_s}));
}

// Evidence edges inside the window, for "previous / next evidence".
export function boundaries(observations, window) {
  const times = new Set();
  for (const o of observations) for (const t of [o.start_s, o.end_s]) {
    if (t >= window.start_s - EPS && t <= window.end_s + EPS) times.add(Math.round(t * 1000) / 1000);
  }
  return [...times].sort((a, b) => a - b);
}

export function jumpTarget(times, t, direction) {
  if (direction > 0) return times.find(x => x > t + 0.05) ?? null;
  for (let i = times.length - 1; i >= 0; i--) if (times[i] < t - 0.05) return times[i];
  return null;
}

export function stepSpeed(current, direction) {
  const i = SPEEDS.findIndex(s => Math.abs(s - current) < EPS);
  const at = i < 0 ? SPEEDS.indexOf(1) : i;
  return SPEEDS[Math.min(Math.max(at + direction, 0), SPEEDS.length - 1)];
}

// Keyboard shortcuts of the player; null when the key is not ours or the user is typing.
export function keyAction(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return null;
  const tag = (e.target?.tagName || '').toUpperCase();
  if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(tag) || e.target?.isContentEditable) return null;
  switch (e.key) {
    case ' ': case 'k': return {type: 'toggle'};
    case 'ArrowLeft': return {type: 'seek', by: e.shiftKey ? -1 : -FRAME_S};
    case 'ArrowRight': return {type: 'seek', by: e.shiftKey ? 1 : FRAME_S};
    case 'j': return {type: 'seek', by: -5};
    case 'l': return {type: 'seek', by: 5};
    case '[': return {type: 'jump', direction: -1};
    case ']': return {type: 'jump', direction: 1};
    case '-': return {type: 'speed', direction: -1};
    case '=': case '+': return {type: 'speed', direction: 1};
    default: return null;
  }
}

export const SHORTCUTS = [
  ['空格 / K', '播放／暂停'], ['← →', '后退／前进 0.1 秒'], ['Shift + ← →', '后退／前进 1 秒'],
  ['J / L', '后退／前进 5 秒'], ['[ ]', '上一个／下一个证据边界'], ['- / +', '减速／加速'],
  ['拖时间尺', '拖动红色播放头，靠近片段边界自动吸附；按住 Alt 拖动不吸附'],
];

// ── Timeline scrubbing: snap points, snapping and ruler ticks ──

/** Snap points from labelled spans ({start_s, end_s, name, kind?}) plus the window's own ends, sorted by time.
 *  When several spans share a time, the first one's label is kept. */
export function snapPoints(spans, window) {
  const byTime = new Map();
  const add = (t, label) => {
    if (!(t >= window.start_s - EPS && t <= window.end_s + EPS)) return;
    const key = Math.round(t * 1000) / 1000;
    if (!byTime.has(key)) byTime.set(key, {t: key, label});
  };
  add(window.start_s, '窗口起点');
  add(window.end_s, '窗口终点');
  for (const s of spans) {
    const kind = s.kind || '识别';
    add(s.start_s, `${s.name} · ${kind}开始`);
    add(s.end_s, `${s.name} · ${kind}${kind === '真值' ? '完成' : '结束'}`);
  }
  return [...byTime.values()].sort((a, b) => a.t - b.t);
}

/** The nearest snap point within `tolerance` seconds of t, else t itself: {t, point}. */
export function snapTime(t, points, tolerance) {
  let best = null;
  for (const p of points) if (Math.abs(p.t - t) <= tolerance && (!best || Math.abs(p.t - t) < Math.abs(best.t - t))) best = p;
  return best ? {t: best.t, point: best} : {t, point: null};
}

const TICK_STEPS = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];

/** Ruler ticks for a window drawn `width` pixels wide: labelled major ticks at least `minGap` pixels apart and
 *  unlabelled minor ticks between them. */
export function rulerTicks(window, width, minGap = 64) {
  const span = window.end_s - window.start_s;
  if (!(span > 0) || !(width > 0)) return [];
  const major = TICK_STEPS.find(s => s / span * width >= minGap) ?? TICK_STEPS.at(-1);
  const minor = major / (major % 5 === 0 && major >= 5 ? 5 : 2);
  const ticks = [];
  for (let i = Math.ceil(window.start_s / minor - EPS); i * minor <= window.end_s + EPS; i++) {
    const t = Math.round(i * minor * 1000) / 1000;
    ticks.push({t, major: Math.abs(t / major - Math.round(t / major)) < 1e-6});
  }
  return ticks;
}
