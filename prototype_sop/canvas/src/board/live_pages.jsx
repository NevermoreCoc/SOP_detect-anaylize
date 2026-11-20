// A 工位现场屏 and B 多工位总览: live state over server-sent events, plus today's totals.
import React, {useEffect, useState} from 'react';
import {api, clock, END_NAMES, FIELD_NAMES, ISSUE_NAMES, pct, progressText, query, rangeBounds, secs, SOURCE_NAMES,
  STEP_STATES} from './api.js';
import {beep, Kpi, Notice, Panel, ResultChip, usePoll, useStationEvents} from './common.jsx';

// Shop-floor state of a live node; older runtimes send only the display state.
function fieldOf(n) {
  if (n.field) return n.field;
  return {done: 'done', active: 'active', review: 'confirm', manual: 'confirm'}[n.state] || 'todo';
}
const nodeKey = n => `${n.check}@${n.target}`;

function StepDetail({node, kiosk}) {
  if (!node) return <p className="empty">本轮开始后，点任一步骤查看它的要求和判断依据。</p>;
  const field = fieldOf(node);
  return <div className={`step-detail f-${field}`}>
    <div className="detail-title"><b>{node.name}</b><span className={`field-chip f-${field}`}>{FIELD_NAMES[field]}</span>
      {node.progress && <span className="muted">{progressText(node.progress)}</span>}</div>
    {node.need && <p className="need">要求：{node.need}</p>}
    {node.reason && <p className={field === 'failed' ? 'reason-card' : 'reason'}>{node.reason}</p>}
    {!kiosk && <p className="muted small">内核状态 {node.kernelStatus} · 显示状态 {STEP_STATES[node.state] || node.state}</p>}
  </div>;
}

const RUNTIME_NAMES = {stopped: '未运行', starting: '启动中', loading: '加载模型', running: '识别中', error: '出错',
  connecting: '连接中'};

function useLive(stationId) {
  const [snapshot, setSnapshot] = useState(null);
  const [alerts, setAlerts] = useState([]);
  const [closed, setClosed] = useState(null);
  const [sound, setSound] = useState(false);
  const connected = useStationEvents(stationId, e => {
    if (e.type === 'state') setSnapshot(e);
    if (e.type === 'cycle_started') { setSnapshot(null); setAlerts([]); setClosed(null); }
    if (e.type === 'issue') {
      setAlerts(a => [{...e, at: Date.now()}, ...a].slice(0, 20));
      if (sound) beep('alert');
    }
    if (e.type === 'cycle_closed') { setClosed({...e, at: Date.now()}); setSnapshot(null); if (sound) beep('done'); }
    if (e.type === 'cycle_discarded') setSnapshot(null);
  });
  return {snapshot, alerts, closed, connected, sound, setSound};
}

export function StationScreen({station, kiosk, reloadStations}) {
  const id = station.id;
  const live = useLive(id);
  const [status, error, reload] = usePoll(() => api(`/api/board/stations/${id}/live`), [id], 3000);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const running = status?.state === 'running';
  const act = async (path, body) => {
    setBusy(true); setMessage(null);
    try { await api(path, {method: 'POST', body: body || {}}); reload(); reloadStations?.(); }
    catch (err) { setMessage(err.message); }
    setBusy(false);
  };
  const snap = live.snapshot;
  const nodes = snap?.nodes || [];
  const names = Object.fromEntries(nodes.map(n => [n.check, n.name]));
  const next = (snap?.next || []).map(n => names[n.check] || n.check);
  const done = nodes.filter(n => fieldOf(n) === 'done').length;
  const [picked, setPicked] = useState(null);
  const due = new Set((snap?.next || []).map(n => n.check));
  const focus = nodes.find(n => nodeKey(n) === picked) || nodes.find(n => fieldOf(n) === 'active') ||
    nodes.find(n => fieldOf(n) === 'failed') || nodes.find(n => due.has(n.check)) || nodes.find(n => fieldOf(n) !== 'done');
  const recentClose = live.closed && Date.now() - live.closed.at < 15000 ? live.closed : null;
  const flash = live.alerts.length && Date.now() - live.alerts[0].at < 4000;
  const cycle = status?.cycle;
  return <div className={`station-screen${flash ? ' flash' : ''}`}>
    <div className="screen-top">
      <div><h1>{station.name}</h1>
        <span className="muted">{station.deploy.recipe.id} v{station.deploy.recipe.version} · 绑定 v{station.deploy.binding.version}
          {status?.recordSource ? ` · ${SOURCE_NAMES[status.recordSource]}` : ''}</span></div>
      <div className="screen-status">
        <span className={`dot-state state-${status?.state || 'stopped'}`}/>{RUNTIME_NAMES[status?.state] || status?.state || '…'}
        {status?.samplesPerS ? <span className="muted"> · {status.samplesPerS} 帧/秒</span> : null}
        {!kiosk && <label className="toggle"><input type="checkbox" checked={live.sound}
          onChange={e => live.setSound(e.target.checked)}/>提示音</label>}
      </div>
    </div>
    {status?.state === 'error' && <Notice tone="danger">实时识别出错：{status.error}</Notice>}
    {error && <Notice tone="danger">{error}</Notice>}
    {message && <Notice tone="danger">{message}</Notice>}
    <div className="step-strip">{nodes.length ? nodes.map((n, i) => <button key={nodeKey(n)}
      className={`strip-step f-${fieldOf(n)}${focus === n ? ' focus' : ''}`} onClick={() => setPicked(nodeKey(n))}
      title={`${n.name}：${FIELD_NAMES[fieldOf(n)]}${n.reason ? `，${n.reason}` : ''}`}>
      <b>{i + 1}</b><span>{n.name}</span><em>{FIELD_NAMES[fieldOf(n)]}</em></button>) :
      <span className="muted">{running ? '等待本轮第一个工步动作…' : '实时识别未运行'}</span>}
    </div>
    <div className="screen-body">
      <div className="screen-video">
        {running ? <img src={`/api/board/stations/${id}/preview.mjpg`} alt="实时画面"/> :
          <div className="video-off">没有实时画面</div>}
        <div className={`banner${recentClose ? ` banner-${recentClose.result}` : ''}`}>
          {recentClose ? <><ResultChip result={recentClose.result}/> 本轮结束 · {secs(recentClose.durationS)} ·
            {END_NAMES[recentClose.endReason] || recentClose.endReason}</> :
            cycle?.state === 'running' ? (next.length ? <>请执行：<b>{next.join('、')}</b></> : <>本轮进行中</>) :
              <>等待开始</>}
        </div>
      </div>
      <div className="screen-side">
        <Panel title="步骤详情"><StepDetail node={focus} kiosk={kiosk}/></Panel>
        <Panel title={cycle?.state === 'running' ? `本轮进度 ${done}/${nodes.length}` : '本轮'}>
          <table className="steps"><tbody>{nodes.map(n => <tr key={nodeKey(n)}
            className={`f-${fieldOf(n)}${focus === n ? ' focus' : ''}`} onClick={() => setPicked(nodeKey(n))}>
            <td>{n.name}</td><td className="muted small">{n.progress ? `${n.progress[0]}/${n.progress[1]}` : ''}</td>
            <td>{FIELD_NAMES[fieldOf(n)]}</td></tr>)}</tbody></table>
          {!nodes.length && <p className="empty">本轮开始后显示每个工步的状态。</p>}
        </Panel>
        <Panel title="本轮提醒">
          {live.alerts.length ? <ul className="alerts">{live.alerts.map((a, i) => <li key={i}>
            <b>{ISSUE_NAMES[a.type] || a.type}</b> {a.message}</li>)}</ul> : <p className="empty">暂无</p>}
        </Panel>
        {status?.lastCycle && <Panel title="上一轮"><ResultChip result={status.lastCycle.result}/>
          <span className="muted"> {clock(status.lastCycle.startedAt)} · {secs(status.lastCycle.durationS)}</span></Panel>}
        {!kiosk && <div className="controls">
          {running ? <button disabled={busy} onClick={() => act(`/api/board/stations/${id}/live/stop`)}>停止实时识别</button> :
            <button className="primary" disabled={busy || station.errors?.length > 0}
              onClick={() => act(`/api/board/stations/${id}/live/start`, {by: '看板'})}>开始实时识别</button>}
          {running && station.cycle.mode === 'external' && cycle?.state !== 'running' &&
            <button onClick={() => act(`/api/board/stations/${id}/cycle`, {action: 'start'})}>开始本轮</button>}
          {running && cycle?.state === 'running' &&
            <button onClick={() => act(`/api/board/stations/${id}/cycle`, {action: 'end'})}>手动结束本轮</button>}
          <a className="link" href={`#/station/${id}?kiosk=1`} target="_blank" rel="noreferrer">全屏工位屏 ↗</a>
        </div>}
        {station.errors?.length > 0 && <Notice tone="danger">工位配置有问题：{station.errors.join('；')}</Notice>}
      </div>
    </div>
  </div>;
}

function StationCard({row, onOpen, feed}) {
  const s = row.station, live = s.live || {state: 'stopped'};
  const snap = feed.snapshots[s.id];
  const done = snap ? snap.nodes.filter(n => n.state === 'done').length : null;
  const tone = live.state === 'error' ? 'danger' : feed.alerting[s.id] ? 'warn' : live.state === 'running' ? 'ok' : 'off';
  return <button className={`station-card tone-${tone}`} onClick={() => onOpen(s.id)}>
    <div className="card-head"><b>{s.name}</b><span className="muted">{RUNTIME_NAMES[live.state] || live.state}</span></div>
    <div className="card-progress">{snap && live.cycle?.state === 'running' ? <>本轮 {done}/{snap.nodes.length}</> :
      <span className="muted">{live.state === 'running' ? '等待下一轮' : '—'}</span>}</div>
    <div className="card-stats"><span>合规率 <b>{pct(row.totals.compliance)}</b></span>
      <span>轮数 <b>{row.totals.cycles}</b></span><span>中位节拍 <b>{secs(row.cycleDuration.median)}</b></span></div>
    {row.lastCycle && <div className="card-last">上一轮 <ResultChip result={row.lastCycle.effective}/>
      <span className="muted">{clock(row.lastCycle.startedAt)}</span></div>}
  </button>;
}

function OverviewFeed({stations, onEvent}) {
  return stations.map(s => <FeedListener key={s.id} id={s.id} onEvent={onEvent}/>);
}

function FeedListener({id, onEvent}) {
  useStationEvents(id, e => onEvent(id, e));
  return null;
}

export function Overview({stations, filters, openStation}) {
  const params = {sources: filters.sources.join(','), ...rangeBounds(filters.range)};
  const [data, error] = usePoll(() => api(`/api/board/overview${query(params)}`), [JSON.stringify(params)], 10000);
  const [feed, setFeed] = useState({events: [], snapshots: {}, alerting: {}});
  const onEvent = (id, e) => setFeed(f => {
    const name = stations.find(s => s.id === id)?.name || id;
    const next = {...f, snapshots: {...f.snapshots}, alerting: {...f.alerting}};
    if (e.type === 'state') next.snapshots[id] = e;
    if (e.type === 'cycle_started') next.alerting[id] = false;
    if (e.type === 'issue') {
      next.alerting[id] = true;
      next.events = [{station: name, text: `${ISSUE_NAMES[e.type] || ''} ${e.message || ''}`, kind: 'issue',
        at: new Date()}, ...f.events].slice(0, 50);
    }
    if (e.type === 'cycle_closed') next.events = [{station: name, kind: e.result, at: new Date(),
      text: `本轮结束 · ${secs(e.durationS)} · ${END_NAMES[e.endReason] || e.endReason}`}, ...f.events].slice(0, 50);
    return next;
  });
  const rows = data?.stations || [];
  const sum = k => rows.reduce((a, r) => a + r.totals[k], 0);
  const ok = sum('ok'), ng = sum('ng');
  return <div className="page">
    <OverviewFeed stations={stations} onEvent={onEvent}/>
    {error && <Notice tone="danger">{error}</Notice>}
    <div className="kpis">
      <Kpi label="轮数" value={sum('cycles')}/>
      <Kpi label="合规率（按轮）" value={pct(ok + ng ? ok / (ok + ng) : null)} sub={`合格 ${ok} · 不合格 ${ng}`}/>
      <Kpi label="待复核" value={sum('pending')} tone={sum('pending') ? 'warn' : null} sub="不计入合规率"/>
      <Kpi label="运行中的工位" value={`${stations.filter(s => s.live?.state === 'running').length}/${stations.length}`}/>
    </div>
    <div className="overview-grid">
      <Panel title="工位">
        <div className="station-cards">{rows.map(r => <StationCard key={r.station.id} row={r} feed={feed}
          onOpen={openStation}/>)}</div>
        {!rows.length && <p className="empty">还没有配置工位（prototype_sop/stations/）。</p>}
      </Panel>
      <Panel title="实时提醒">
        {feed.events.length ? <ul className="feed">{feed.events.map((e, i) => <li key={i} className={`feed-${e.kind}`}>
          <span className="muted">{e.at.toLocaleTimeString()}</span> <b>{e.station}</b> {e.kind !== 'issue' &&
            <ResultChip result={e.kind}/>} {e.text}</li>)}</ul> : <p className="empty">打开本页后的提醒会显示在这里。</p>}
      </Panel>
    </div>
  </div>;
}

export function DemoTools({station, onChange}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const [runId, setRunId] = useState('');
  const call = async (fn, done) => {
    setBusy(true); setMessage(null);
    try { const r = await fn(); setMessage(done(r)); onChange?.(); } catch (err) { setMessage(err.message); }
    setBusy(false);
  };
  useEffect(() => setMessage(null), [station?.id]);
  if (!station) return null;
  const base = `/api/board/stations/${station.id}`;
  return <details className="demo-tools"><summary>演示数据与导入</summary>
    <p className="muted">合成演示轮由内核按合成事件判定，不是模型输出，也不是实测耗时；单独存放，统计默认不计入，选“合成演示”数据源才看得到。</p>
    <div className="row">
      <button disabled={busy} onClick={() => call(() => api(`${base}/synthetic`, {method: 'POST', body: {count: 200,
        seed: Date.now() % 100000}}), r => `已生成 ${r.written} 轮合成演示数据`)}>生成 200 轮合成演示</button>
      <button disabled={busy} onClick={() => call(() => api(`${base}/synthetic`, {method: 'DELETE'}),
        r => `已清除 ${r.removed} 轮合成演示数据`)}>清除合成演示</button>
    </div>
    <div className="row"><input value={runId} onChange={e => setRunId(e.target.value)} placeholder="20261118-143943-65ff"/>
      <button disabled={busy || !runId.trim()} onClick={() => call(() => api(`${base}/import-run`, {method: 'POST',
        body: {runId: runId.trim()}}), r => `已导入为回放轮 ${r.id}`)}>把平台运行导入为回放轮</button></div>
    {message && <p className="muted">{message}</p>}
  </details>;
}
