// Shared pieces of the board pages.
import React, {useEffect, useRef, useState} from 'react';
import {RESULT_NAMES} from './api.js';
import {Icon} from './icons.jsx';

const ICONS = {ok: '✓', ng: '✕', review: '?'};

export function ResultChip({result}) {
  return <span className={`chip chip-${result}`}>{ICONS[result]} {RESULT_NAMES[result]}</span>;
}

// tone: good | warn | bad. `children` go under the number at full width (a small chart, a split bar).
export function Kpi({label, value, sub, tone, icon, children}) {
  return <div className={`kpi${tone ? ` kpi-${tone}` : ''}`}>{icon && <span className="kpi-icon"><Icon name={icon} size={24}/></span>}
    <div className="kpi-body"><div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>{sub ? <div className="kpi-sub">{sub}</div> : null}</div>
    {children && <div className="kpi-extra">{children}</div>}</div>;
}

export function Panel({title, extra, children, className = ''}) {
  return <section className={`panel ${className}`}><header className="panel-head"><h2>{title}</h2>{extra}</header>
    {children}</section>;
}

export function Notice({tone = 'info', children}) {
  return <div className={`notice notice-${tone}`}>{children}</div>;
}

// Re-fetch every `every` ms while mounted; returns [data, error, reload, time of the last success].
export function usePoll(load, deps, every = 15000) {
  const [state, setState] = useState({data: null, error: null, at: null});
  const tick = useRef(0);
  const run = () => {
    const n = ++tick.current;
    return load().then(data => n === tick.current && setState({data, error: null, at: Date.now()}),
      error => n === tick.current && setState(s => ({...s, error: error.message})));
  };
  useEffect(() => {
    setState({data: null, error: null, at: null});
    run();
    const timer = every ? setInterval(run, every) : null;
    return () => { tick.current++; if (timer) clearInterval(timer); };
  }, deps);
  return [state.data, state.error, run, state.at];
}

// Current time, re-rendering every `every` ms: ages and timeouts must advance even when no data arrives.
export function useNow(every = 1000) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), every); return () => clearInterval(t); }, [every]);
  return now;
}

// Server-sent events of one station; handler receives each parsed event.
// Returns null before the first connection, then whether the stream is up.
// A browser allows about 6 connections per server, shared by all its tabs, so a tab left in the background gives its
// stream back. `keep` holds it open there too (a screen that must still sound its alerts).
const HIDDEN_CLOSE_MS = 20000;
export function useStationEvents(stationId, handler, keep = false) {
  const ref = useRef(handler);
  ref.current = handler;
  const [connected, setConnected] = useState(null);
  const awake = useAwake(keep);
  useEffect(() => { setConnected(null); }, [stationId]);
  useEffect(() => {
    if (!stationId || !awake) return undefined;
    let source = null, retry = null;
    const open = () => {
      source = new EventSource(`/api/board/stations/${stationId}/events`);
      source.onopen = () => setConnected(true);
      source.onerror = () => {
        setConnected(false);
        // The browser reconnects by itself after a dropped stream, but gives up after an HTTP error.
        if (source.readyState === EventSource.CLOSED) { clearTimeout(retry); retry = setTimeout(open, 3000); }
      };
      source.onmessage = e => { try { ref.current(JSON.parse(e.data)); } catch { /* malformed event ignored */ } };
    };
    open();
    return () => { clearTimeout(retry); source.close(); setConnected(false); };
  }, [stationId, awake]);
  return connected;
}

// False once the page has been in the background for a while; true again as soon as it is shown.
export function useAwake(keep = false) {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    let timer = null;
    const update = () => {
      clearTimeout(timer);
      if (document.hidden) timer = setTimeout(() => setHidden(true), HIDDEN_CLOSE_MS);
      else setHidden(false);
    };
    update();
    document.addEventListener('visibilitychange', update);
    return () => { clearTimeout(timer); document.removeEventListener('visibilitychange', update); };
  }, []);
  return keep || !hidden;
}

// One audio context for the page: browsers keep it silent until the page is touched once, and limit how many exist.
let audio = null;
function audioContext() {
  if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)();
  return audio;
}

// Alert sound of one station, remembered on this machine (the full-screen page opens in its own tab).
// `blocked`: switched on, but the browser still waits for the first touch of the page.
export function useSound(stationId) {
  const key = `sound:${stationId}`;
  const [on, setOn] = useState(() => store(key, false));
  const [blocked, setBlocked] = useState(false);
  useEffect(() => { setOn(store(key, false)); }, [key]);
  useEffect(() => {
    if (!on) { setBlocked(false); return undefined; }
    let ctx;
    try { ctx = audioContext(); } catch { return undefined; /* audio unavailable */ }
    const update = () => setBlocked(ctx.state !== 'running');
    const unlock = () => { ctx.resume().then(update, () => {}); };
    update();
    ctx.addEventListener('statechange', update);
    window.addEventListener('pointerdown', unlock);
    window.addEventListener('keydown', unlock);
    return () => {
      ctx.removeEventListener('statechange', update);
      window.removeEventListener('pointerdown', unlock);
      window.removeEventListener('keydown', unlock);
    };
  }, [on]);
  const change = value => {
    setOn(value);
    save(key, value);
    if (value) { try { audioContext().resume().then(() => beep('done'), () => {}); } catch { /* audio unavailable */ } }
  };
  return {on, blocked, change};
}

export function beep(kind = 'alert') {
  try {
    const ctx = audioContext();
    if (ctx.state !== 'running') return;   // a sound queued now would come out late, at the first touch
    const osc = ctx.createOscillator(), gain = ctx.createGain();
    osc.frequency.value = kind === 'alert' ? 880 : 520;
    gain.gain.value = 0.08;
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + (kind === 'alert' ? 0.35 : 0.15));
    osc.onended = () => { osc.disconnect(); gain.disconnect(); };
  } catch { /* audio unavailable */ }
}

export function store(key, fallback) {
  try { const v = localStorage.getItem(`sop-board:${key}`); return v === null ? fallback : JSON.parse(v); }
  catch { return fallback; }
}
export function save(key, value) {
  try { localStorage.setItem(`sop-board:${key}`, JSON.stringify(value)); } catch { /* storage unavailable */ }
}
