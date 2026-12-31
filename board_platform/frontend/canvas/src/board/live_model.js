// Live-screen state without React: which data can be trusted, what the operator should see, and which steps failed.
// Nothing is judged here: results, outcomes and issues are the Orin kernel's.
import {ISSUE_NAMES, keyframeUrl, OUTCOME_FIELD} from './api.js';

// Same limit the board server uses for "Orin stopped reporting" (EdgeReceiver.stale_after_s).
export const STALE_AFTER_MS = 15000;
// The kernel publishes a snapshot about every second; past this the 3 s poll is the better source.
export const SNAPSHOT_FRESH_MS = 10000;

// While a cycle runs these only mean "not reached yet"; they count once the cycle has ended.
const PENDING_ISSUES = new Set(['missing_step', 'incomplete_requirement']);

// Shop-floor state of a live node; older runtimes send only the display state.
export function fieldOf(n) {
  if (n.field) return n.field;
  return {done: 'done', active: 'active', review: 'confirm', manual: 'confirm'}[n.state] || 'todo';
}
export const nodeKey = n => `${n.check}@${n.target}`;

// issues --------------------------------------------------------------------

// The issue carried by a live event, or null. Orin sends {type: 'issue', issue: <kind>}; versions before 2026-12-24
// sent the kind as the event type itself ({type: 'wrong_order', …}), so both are read.
export function issueOf(event) {
  const kind = event.type === 'issue' ? event.issue || null : ISSUE_NAMES[event.type] ? event.type : undefined;
  if (kind === undefined || PENDING_ISSUES.has(kind)) return null;
  return {kind, label: event.label ?? null, target: event.target_id ?? null, message: event.message || ''};
}

// Issues already standing in a snapshot of a running cycle.
export function standingIssues(snapshot) {
  return (snapshot?.issues || []).map(i => issueOf({...i, type: 'issue', issue: i.type})).filter(Boolean);
}

export const issueKey = i => [i.kind, i.label, i.target, i.message].join('|');

// Newest first, each issue once; `added` tells whether anything is new.
export function mergeIssues(alerts, issues, at) {
  const known = new Set(alerts.map(issueKey));
  const fresh = issues.filter(i => !known.has(issueKey(i)) && known.add(issueKey(i)));
  return {added: fresh.length > 0, alerts: fresh.length ? [...fresh.map(i => ({...i, at})), ...alerts] : alerts};
}

// The list after a snapshot: what no longer stands leaves it (the kernel withdraws an issue once the step was redone).
export function syncIssues(alerts, snapshot, at) {
  if (!snapshot?.issues) return {added: false, alerts};
  const standing = standingIssues(snapshot), keys = new Set(standing.map(issueKey));
  return mergeIssues(alerts.filter(a => keys.has(issueKey(a))), standing, at);
}

// freshness -----------------------------------------------------------------

// Can the numbers on screen be read as "now"?
// loading | offline (board server unreachable) | lost (Orin stopped reporting) | waiting (Orin never reported) | ok
export function linkOf({status, polledAt, error, now, every}) {
  if (!status) return error ? 'offline' : 'loading';
  if (now - polledAt > every + STALE_AFTER_MS) return 'offline';
  if (status.state === 'disconnected') return status.lastStatus ? 'lost' : 'waiting';
  return 'ok';
}

// When the shown data was last true (ms), for "数据停在 …".
export function lastSeenAt(link, status, polledAt) {
  if (link !== 'offline' && link !== 'lost') return null;
  // Orin may have been silent already when the board server went away.
  if (status?.state === 'disconnected') {
    return Number.isFinite(status.lastContactAgeS) ? polledAt - status.lastContactAgeS * 1000 : null;
  }
  return polledAt || null;
}

// running | paused | camera (no picture reaches recognition) | the runtime's other states.
// Pausing or losing the camera keeps the runtime "running" although nothing is recognised.
export function activityOf(status) {
  const state = status?.state || 'stopped';
  if (state !== 'running') return state;
  return status.paused ? 'paused' : status.source?.state === 'reconnecting' ? 'camera' : state;
}
export function recognitionLabel(status) {
  return {running: '识别中', paused: '已暂停', camera: '相机中断'}[activityOf(status)] || '未识别';
}

// cycles --------------------------------------------------------------------

const startedMs = c => Date.parse(c?.startedAt) || 0;

// The most recently started finished cycle among the live event and the heartbeat; the one that lists its steps wins a tie.
export function newestCycle(...cycles) {
  return cycles.filter(Boolean).reduce((a, b) => (startedMs(b) > startedMs(a) || (a && startedMs(b) === startedMs(a) && b.steps && !a.steps) ? b : a), null);
}

// A heartbeat sent just before the close still says the closed cycle is running.
function beforeClose(status, polledAt, closed) {
  return Boolean(closed) && polledAt < closed.at + SNAPSHOT_FRESH_MS && startedMs(status.lastCycle) < startedMs(closed);
}

// Snapshots come every second: a heartbeat clearly later than the last one, saying no cycle runs, is right.
const outdated = (pushed, seenAt) => Boolean(seenAt) && seenAt > pushed.at + 3000;

// The snapshot of the running cycle (null when none) and whether a cycle is running.
export function currentCycle({status, polledAt, link, pushed, connected, closed, now}) {
  if (link === 'lost' || link === 'offline') {
    const last = status?.lastStatus || status;
    const cycle = last?.cycle?.state === 'running' && !beforeClose(last, polledAt, closed) ? last.cycle : null;
    const recent = pushed && (cycle || !outdated(pushed, lastSeenAt(link, status, polledAt))) ? pushed.data : null;
    return {snapshot: recent || cycle?.snapshot || null, running: Boolean(recent || cycle)};
  }
  // Recognition broke down: keep how far the cycle got, shown as interrupted. (Stopping by hand discards the cycle.)
  const broken = status?.state === 'error' && status.cycle?.state === 'running' && !beforeClose(status, polledAt, closed);
  if (link === 'ok' && broken) return {snapshot: status.cycle.snapshot || null, running: true};
  if (link !== 'ok' || status.state !== 'running') return {snapshot: null, running: false};
  if (pushed && connected && now - pushed.at <= SNAPSHOT_FRESH_MS &&
    (status.cycle?.state === 'running' || !outdated(pushed, polledAt))) return {snapshot: pushed.data, running: true};
  const running = status.cycle?.state === 'running' && !beforeClose(status, polledAt, closed);
  return {snapshot: running ? status.cycle.snapshot || null : null, running};
}

// What the main line of the station screen is about. Broken data and stopped recognition always win over instructions
// and results: a big 合格 must never hang over work nobody is watching.
export function phaseOf({link, activity, running, last}) {
  if (link !== 'ok') return link;
  if (activity !== 'running') return activity === 'paused' || activity === 'camera' ? activity : 'stopped';
  return running ? 'running' : last ? 'result' : 'ready';
}

// Identity of the running cycle and its start (stream seconds). Orin versions without `cycleKey` have no live key frames.
// A pushed snapshot can be one cycle ahead of the last heartbeat: the start is known only when both mean the same cycle.
export function cycleOf(status, snapshot) {
  const beat = status?.cycle || status?.lastStatus?.cycle, key = snapshot?.cycleKey ?? beat?.cycleKey ?? null;
  return {key, start: (beat?.cycleKey ?? null) === key ? beat?.start ?? null : null};
}

// key frames ----------------------------------------------------------------

// Announced frames of one cycle: {cycle, frames: {key: {t, v}}}. Another cycle's frame starts a new set.
export function addFrame(set, event) {
  const frames = set?.cycle === event.cycle ? set.frames : {};
  return {cycle: event.cycle, frames: {...frames, [event.key]: {t: event.t, v: event.v}}};
}

// Key frames of the running cycle, by step key: what the poll listed and what was announced since, newest version first.
// Frames of any other cycle are ignored, so the last part's pictures never show up on the next one.
export function liveFrames(stationId, {key: cycle, start}, ...sets) {
  const found = new Map();
  if (!cycle) return found;
  for (const set of sets) {
    if (set?.cycle !== cycle) continue;
    for (const [key, {t, v}] of Object.entries(set.frames)) {
      if (found.has(key) && found.get(key).v >= v) continue;
      found.set(key, {v, at: Number.isFinite(start) && t >= start ? t - start : null,
        url: `/api/board/stations/${stationId}/live/keyframes/${cycle}/${encodeURIComponent(`${key.replace('@', '__')}.jpg`)}?v=${v}`});
    }
  }
  return found;
}

// Key frames stored with a finished cycle.
export function cycleFrames(cycle) {
  const start = cycle?.window?.start_s;
  return new Map(Object.entries(cycle?.keyframes || {}).map(([key, {t}]) => [key, keyframeUrl(cycle, key) &&
    {url: keyframeUrl(cycle, key), at: Number.isFinite(start) && t >= start ? t - start : null}]).filter(([, f]) => f));
}

// Final step states of a finished cycle in the shape of live nodes.
export function closedNodes(cycle) {
  return (cycle?.steps || []).map(s => ({...s, field: OUTCOME_FIELD[s.outcome] || 'todo'}));
}

const matches = (issue, step) => issue.label === step.check &&
  (!step.target || !issue.target_id || issue.target_id === step.target);

// Why a cycle is not OK: the steps the kernel failed (or, for 待复核, could not confirm), each with the kind of issue.
// Issues tied to no step are kept when there is no such step, so an NG never shows without a reason.
export function problemSteps(cycle) {
  if (!cycle || cycle.result === 'ok') return [];
  const issues = cycle.issues || [];
  const outcome = cycle.result === 'review' ? 'uncertain' : 'failed';
  const steps = (cycle.steps || []).filter(s => s.outcome === outcome).map(s => {
    const own = issues.filter(i => matches(i, s));
    const main = own.find(i => i.type !== 'missing_step') || own[0];
    return {key: nodeKey(s), name: s.name, kind: outcome === 'failed' && main ? ISSUE_NAMES[main.type] || main.type : null,
      reason: s.reason || main?.message || null};
  });
  if (steps.length) return steps;
  return issues.filter(i => i.message).map((i, n) => ({key: `issue-${n}`, name: i.message,
    kind: ISSUE_NAMES[i.type] || i.type, reason: null}));
}
