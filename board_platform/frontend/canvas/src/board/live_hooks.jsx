// Shared by the live pages: the event stream of one station, the record of a finished cycle, and display names.
import React, {useEffect, useRef, useState} from 'react';
import {api} from './api.js';
import {beep, useSound, useStationEvents} from './common.jsx';
import {addFrame, issueOf, mergeIssues, newestCycle, problemSteps, SNAPSHOT_FRESH_MS, syncIssues} from './live_model.js';

export const LIVE_POLL_MS = 3000, OVERVIEW_POLL_MS = 10000;

export const RUNTIME_NAMES = {stopped: '未运行', starting: '启动中', loading: '加载模型', running: '识别中', error: '出错',
  connecting: '连接中', disconnected: 'Orin 未连接'};
export const VIDEO_KIND_NAMES = {live: '实时视频', replay: '回放录像'};
export const videoKindOf = station => station.videoKind || (station.source?.kind === 'file' ? 'replay' : 'live');
export const ACCELERATOR_NAMES = {CPU: 'CPU', GPU: 'GPU', NPU: 'NPU（Jetson AGX Orin）'};

// Events of one station. `status` is the page's own poll: it takes over whenever the stream is down or silent, so an alert
// or a finished cycle is late by one poll at most, never lost.
export function useLive(stationId, status, polledAt) {
  const [pushed, setPushed] = useState(null);   // {data, at}: latest snapshot of the running cycle
  const [alerts, setAlerts] = useState([]);
  const [closed, setClosed] = useState(null);
  const [frames, setFrames] = useState(null);   // key frames announced for the running cycle
  const sound = useSound(stationId);
  const known = useRef([]), primed = useRef(false), start = useRef(null), told = useRef(null);
  const setKnown = list => { known.current = list; setAlerts(list); };
  const [flashAt, setFlashAt] = useState(0);
  const alarm = () => { setFlashAt(Date.now()); if (sound.on) beep('alert'); };
  const apply = (merged, quiet) => {
    if (merged.alerts !== known.current) setKnown(merged.alerts);
    if (merged.added && !quiet) alarm();
  };
  // What already stood when the page opened is listed, not sounded.
  const sync = snapshot => { apply(syncIssues(known.current, snapshot, Date.now()), !primed.current); primed.current = true; };
  const finish = cycle => {
    if (newestCycle(told.current, cycle) === told.current) return;   // already announced
    if (told.current && sound.on) beep(cycle.result === 'ng' ? 'alert' : 'done');
    told.current = cycle;
  };
  const connected = useStationEvents(stationId, e => {
    const issue = issueOf(e);
    if (issue) apply(mergeIssues(known.current, [issue], Date.now()));
    if (e.type === 'camera_lost') alarm();
    if (e.type === 'keyframe') setFrames(old => addFrame(old, e));
    if (e.type === 'state') {
      setPushed({data: e, at: Date.now()});
      sync(e);
    }
    if (e.type === 'cycle_started') { setPushed(null); setKnown([]); primed.current = true; start.current = null; }
    if (e.type === 'cycle_closed') {
      setClosed({...e, at: Date.now()});
      setPushed(null);
      told.current = told.current || {};
      finish(e);
    }
    if (e.type === 'cycle_discarded') { setPushed(null); setKnown([]); }
  }, sound.on);   // with the sound on, a page in the background must still hear its alerts
  useEffect(() => {
    if (!status || status.state === 'disconnected') return;
    if (told.current) { if (status.lastCycle) finish(status.lastCycle); } else told.current = status.lastCycle || {};
    if (connected && pushed && Date.now() - pushed.at <= SNAPSHOT_FRESH_MS) return;
    const cycle = status.cycle?.state === 'running' ? status.cycle : null;
    if (!cycle) { primed.current = true; return; }
    if (start.current !== null && cycle.start !== start.current) setKnown([]);
    start.current = cycle.start ?? null;
    if (cycle.snapshot) sync(cycle.snapshot);
  }, [polledAt]);
  return {pushed, alerts, closed, frames, connected, sound, flashAt};
}

// Full record of a finished cycle: heartbeats and events lack the reasons, and a reloaded page has only the id.
export function useCycleRecord(stationId, cycle) {
  const [record, setRecord] = useState(null);
  const id = cycle?.id;
  useEffect(() => {
    if (!id) return undefined;
    let live = true, timer = null;
    const load = () => api(`/api/board/stations/${stationId}/cycles/${encodeURIComponent(id)}`)
      .then(r => live && setRecord(r), () => { if (live) timer = setTimeout(load, 5000); });   // may not be uploaded yet
    load();
    return () => { live = false; clearTimeout(timer); };
  }, [stationId, id]);
  return record && record.id === id ? record : cycle;
}

// Steps that made a cycle 不合格 / 待复核. `isAway(check)`: the step belongs to another screen; `titleOf(check, name)`: short name.
export function Problems({cycle, isAway = () => false, titleOf = (check, name) => name}) {
  const problems = problemSteps(cycle);
  if (!problems.length) return null;
  const name = p => titleOf(p.key, p.name);
  // 步骤多时只列名字，原因点步骤卡片看，避免把画面挤出屏幕。
  if (problems.length > 3) return <p className="st-problem-names">{problems.length} 步有问题：<b>{problems.map(name).join('、')}</b></p>;
  return <ul className="st-problems">{problems.map(p => <li key={p.key}><b>{name(p)}</b>
    {p.kind && <span className={`field-chip ${cycle.result === 'review' ? 'f-confirm' : 'f-failed'}`}>{p.kind}</span>}
    {isAway(p.key) && <span className="st-away">不在本屏</span>}
    {p.reason && <span className="st-problem-reason" title={p.reason}>{p.reason}</span>}</li>)}</ul>;
}

export function cycleEnd(cycle) {
  return cycle.endedAt ? Date.parse(cycle.endedAt) : Date.parse(cycle.startedAt) + (cycle.durationS || 0) * 1000;
}
