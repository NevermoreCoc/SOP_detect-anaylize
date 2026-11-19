// Shared pieces of the board pages.
import React, {useEffect, useRef, useState} from 'react';
import {RESULT_NAMES} from './api.js';

const ICONS = {ok: '✓', ng: '✕', review: '?'};

export function ResultChip({result, reviewed}) {
  return <span className={`chip chip-${result}`}>{ICONS[result]} {RESULT_NAMES[result]}{reviewed ? '（复核）' : ''}</span>;
}

export function Kpi({label, value, sub, tone}) {
  return <div className={`kpi${tone ? ` kpi-${tone}` : ''}`}><div className="kpi-label">{label}</div>
    <div className="kpi-value">{value}</div>{sub ? <div className="kpi-sub">{sub}</div> : null}</div>;
}

export function Panel({title, extra, children, className = ''}) {
  return <section className={`panel ${className}`}><header className="panel-head"><h2>{title}</h2>{extra}</header>
    {children}</section>;
}

export function Notice({tone = 'info', children}) {
  return <div className={`notice notice-${tone}`}>{children}</div>;
}

// Re-fetch every `every` ms while mounted; returns [data, error, reload].
export function usePoll(load, deps, every = 15000) {
  const [state, setState] = useState({data: null, error: null});
  const tick = useRef(0);
  const run = () => {
    const n = ++tick.current;
    load().then(data => n === tick.current && setState({data, error: null}),
      error => n === tick.current && setState(s => ({data: s.data, error: error.message})));
  };
  useEffect(() => {
    setState({data: null, error: null});
    run();
    const timer = every ? setInterval(run, every) : null;
    return () => { tick.current++; if (timer) clearInterval(timer); };
  }, deps);
  return [state.data, state.error, run];
}

// Server-sent events of one station; handler receives each parsed event.
export function useStationEvents(stationId, handler) {
  const ref = useRef(handler);
  ref.current = handler;
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (!stationId) return undefined;
    const source = new EventSource(`/api/board/stations/${stationId}/events`);
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);
    source.onmessage = e => { try { ref.current(JSON.parse(e.data)); } catch { /* malformed event ignored */ } };
    return () => source.close();
  }, [stationId]);
  return connected;
}

export function beep(kind = 'alert') {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator(), gain = ctx.createGain();
    osc.frequency.value = kind === 'alert' ? 880 : 520;
    gain.gain.value = 0.08;
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + (kind === 'alert' ? 0.35 : 0.15));
  } catch { /* audio unavailable */ }
}

export function store(key, fallback) {
  try { const v = localStorage.getItem(`sop-board:${key}`); return v === null ? fallback : JSON.parse(v); }
  catch { return fallback; }
}
export function save(key, value) {
  try { localStorage.setItem(`sop-board:${key}`, JSON.stringify(value)); } catch { /* storage unavailable */ }
}
