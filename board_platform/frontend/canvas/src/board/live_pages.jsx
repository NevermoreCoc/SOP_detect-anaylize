// A 工位现场屏 and B 多工位总览: live state over server-sent events, plus today's totals.
import React, {useEffect, useState} from 'react';
import {api, clock, END_NAMES, FIELD_NAMES, ISSUE_NAMES, mmss, pct, progressText, query, rangeBounds, secs, SOURCE_NAMES,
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
    {!kiosk && node.kernelStatus && <p className="muted small">内核状态 {node.kernelStatus} · 显示状态 {STEP_STATES[node.state] || node.state}</p>}
  </div>;
}

const RUNTIME_NAMES = {stopped: '未运行', starting: '启动中', loading: '加载模型', running: '识别中', error: '出错',
  connecting: '连接中', disconnected: 'Orin 未连接'};
const VIDEO_KIND_NAMES = {live: '实时视频', replay: '回放录像'};
const videoKindOf = station => station.videoKind || (station.source?.kind === 'file' ? 'replay' : 'live');
const ACCELERATOR_NAMES = {CPU: 'CPU', GPU: 'GPU', NPU: 'NPU（Jetson AGX Orin）'};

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

export function StationScreen({station, kiosk, videoMode = null}) {
  const id = station.id;
  const modeQuery = videoMode ? `?mode=${videoMode}` : '';
  const live = useLive(id);
  const [status, error, refreshStatus] = usePoll(() => api(`/api/board/stations/${id}/live${modeQuery}`), [id, videoMode], 3000);
  // 相机装歪时在看板端旋转画面；角度存在看板本机，切工位时重新取该工位的设置。
  const [rotation, setRotation] = useState(() => station.display?.rotation || 0);
  const [rotationError, setRotationError] = useState(null);
  const [playbackError, setPlaybackError] = useState(null);
  useEffect(() => {
    setRotation(station.display?.rotation || 0);
    setRotationError(null);
    setPlaybackError(null);
  }, [id]);
  const rotate = () => {
    const previous = rotation;
    const next = (rotation + 90) % 360;
    setRotation(next);
    api(`/api/board/stations/${id}/display`, {method: 'POST', body: {rotation: next}})
      .then(() => setRotationError(null))
      .catch(err => { setRotation(previous); setRotationError(err.message); });
  };
  const fastForward = () => {
    api(`/api/board/stations/${id}/playback`, {method: 'POST', body: {action: 'fastForward', seconds: 30}})
      .then(() => { setPlaybackError(null); refreshStatus(); })
      .catch(err => setPlaybackError(err.message));
  };
  const running = status?.state === 'running';
  const attached = Boolean(status?.attached);
  const playback = status?.playback;
  const videoKind = videoMode || videoKindOf(station);
  const replay = videoKind === 'replay';
  const video = status?.video;
  const localVideo = video?.mode === 'local' && video?.available;
  const standbyVideo = video?.mode === 'edge-standby' && video?.available;
  const showVideo = Boolean(video?.available);
  const videoError = video?.mode === 'local' && video?.error;
  // Orin 已按心跳同步的旋转角度先旋转画面再画框（标签正向）；还没同步的部分由页面补转，避免画面歪斜
  const applied = status?.previewRotation || 0;
  const cssRotation = ((rotation - applied) % 360 + 360) % 360;
  const cycle = status?.cycle;
  const snap = live.snapshot || cycle?.snapshot;
  // Orin 上报的实际版本优先；未连接或旧版 Orin 未上报时退回工位文件里的上线指针。
  const deploy = status?.deploy || station.deploy;
  // 本轮还没开始（没有实时快照）时先按工艺列出待执行步骤，避免工位屏上方步骤区空白。
  const recipeSteps = station.steps || [];
  const nodes = snap?.nodes?.length ? snap.nodes : recipeSteps.map(s => ({...s, state: 'todo'}));
  const names = Object.fromEntries(nodes.map(n => [n.check, n.name]));
  const next = (snap?.next || []).map(n => names[n.check] || n.check);
  const done = nodes.filter(n => fieldOf(n) === 'done').length;
  const [picked, setPicked] = useState(null);
  const due = new Set((snap?.next || []).map(n => n.check));
  const focus = nodes.find(n => nodeKey(n) === picked) || nodes.find(n => fieldOf(n) === 'active') ||
    nodes.find(n => fieldOf(n) === 'failed') || nodes.find(n => due.has(n.check)) || nodes.find(n => fieldOf(n) !== 'done');
  const recentClose = live.closed && Date.now() - live.closed.at < 15000 ? live.closed : null;
  const flash = live.alerts.length && Date.now() - live.alerts[0].at < 4000;
  return <div className={`station-screen${flash ? ' flash' : ''}`}>
    <div className="screen-top">
      <div><h1>{station.name}</h1>
        <span className="muted">{deploy.recipe.id} v{deploy.recipe.version} · 绑定 v{deploy.binding.version}
          {status?.recordSource ? ` · ${SOURCE_NAMES[status.recordSource]}` : ''}</span></div>
      <div className="screen-status">
        <span className={`dot-state state-${status?.state || 'stopped'}`}/>{attached ? '已接入' : '未接入'} · {running ? '识别中' : '未识别'}
        {!running && status?.state && status.state !== 'stopped' &&
          <span className="muted">（{RUNTIME_NAMES[status.state] || status.state}）</span>}
        <span className="muted"> · 视频：{VIDEO_KIND_NAMES[videoKind]}</span>
        {playback?.kind === 'replay' && playback?.positionS !== null && playback?.positionS !== undefined &&
          <span className="muted"> · 回放 {mmss(playback.positionS)}{playback.durationS ? ` / ${mmss(playback.durationS)}` : ''}</span>}
        {status?.accelerator ? <span className="muted"> · 识别设备：{ACCELERATOR_NAMES[status.accelerator] || status.accelerator}</span> : null}
        {status?.samplesPerS ? <span className="muted"> · {status.samplesPerS} 帧/秒</span> : null}
        {video?.mode === 'local' ? <span className="muted"> · 画面：本地视频源</span> : null}
        {video?.mode === 'edge-standby' ? <span className="muted"> · 画面：Orin 实时视频（未检测）</span> : null}
        {replay && playback?.kind === 'replay' && <button type="button" className="rotate-btn" onClick={fastForward}
          title="录像回放快进 30 秒，Orin 识别会跟随同一位置">快进 30 秒</button>}
        <button type="button" className="rotate-btn" onClick={rotate}
          title="顺时针旋转画面 90°，点一次转一次">画面旋转 {rotation}°</button>
        {!kiosk && <label className="toggle"><input type="checkbox" checked={live.sound}
          onChange={e => live.setSound(e.target.checked)}/>提示音</label>}
      </div>
    </div>
    {status?.state === 'error' && <Notice tone="danger">实时识别出错：{status.error}</Notice>}
    {status?.state === 'disconnected' &&
      <Notice tone="danger">未收到 Orin 数据：{status.error}。{localVideo ? '当前显示本地视频源画面；' : standbyVideo ? '当前显示 Orin 独立实时视频；' : ''}请检查边缘服务、网络和 Orin 的看板接收地址。</Notice>}
    {status?.connection === 'connected' && !running && showVideo &&
      <Notice>Orin 实时识别未运行（{status.state}），当前只显示视频画面，检测与判定暂停。</Notice>}
    {error && <Notice tone="danger">{error}</Notice>}
    {rotationError && <Notice tone="danger">画面旋转保存失败：{rotationError}</Notice>}
    {playbackError && <Notice tone="danger">录像快进失败：{playbackError}</Notice>}
    <div className="step-strip">{nodes.length ? nodes.map((n, i) => <button key={nodeKey(n)}
      className={`strip-step f-${fieldOf(n)}${focus === n ? ' focus' : ''}`} onClick={() => setPicked(nodeKey(n))}
      title={`${n.name}：${FIELD_NAMES[fieldOf(n)]}${n.reason ? `，${n.reason}` : ''}`}>
      <b>{i + 1}</b><span>{n.name}</span><em>{FIELD_NAMES[fieldOf(n)]}</em></button>) :
      <span className="muted">{running ? '等待本轮第一个工步动作…' : '实时识别未运行'}</span>}
    </div>
    <div className="screen-body">
      <div className="screen-video">
        {showVideo ? <div className="video-frame">
          <img className={`rot-${cssRotation}`} src={`/api/board/stations/${id}/preview.mjpg${modeQuery}`}
            alt={localVideo ? '本地视频源画面' : standbyVideo ? 'Orin 实时视频画面' : '实时画面'}/>
        </div> : <div className="video-off">{videoError ? `本地视频源不可用：${videoError}`
          : videoKind === 'live' && !attached ? '实时视频未接入' : '没有实时画面'}</div>}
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
          <a className="link" href={`#/station/${id}?kiosk=1`} target="_blank" rel="noreferrer">全屏工位屏 ↗</a>
        </div>}
        {station.errors?.length > 0 && <Notice tone="danger">工位配置有问题：{station.errors.join('；')}</Notice>}
      </div>
    </div>
  </div>;
}

function StationCard({row, onOpen, feed, videoMode}) {
  const s = row.station, live = s.live || {state: 'stopped'};
  const attached = videoMode === 'live' ? live.attachedLive : videoMode === 'replay' ? live.attachedReplay : live.attached;
  const snap = feed.snapshots[s.id];
  const done = snap ? snap.nodes.filter(n => n.state === 'done').length : null;
  const tone = live.state === 'error' ? 'danger' : feed.alerting[s.id] ? 'warn' : live.state === 'running' ? 'ok' : 'off';
  return <button className={`station-card tone-${tone}`} onClick={() => onOpen(s.id)}>
    <div className="card-head"><b>{s.name}</b><span className="muted">{attached ? '已接入' : '未接入'} · {live.state === 'running' ? '识别中' : '未识别'} · {VIDEO_KIND_NAMES[videoMode || videoKindOf(s)]}</span></div>
    <div className="card-progress">{snap && live.cycle?.state === 'running' ? <>本轮 {done}/{snap.nodes.length}</> :
      <span className="muted">{live.state === 'running' ? '等待下一轮' : '—'}</span>}</div>
    <div className="card-stats"><span>合规率 <b>{pct(row.totals.compliance)}</b></span>
      <span>轮数 <b>{row.totals.cycles}</b></span><span>中位节拍 <b>{secs(row.cycleDuration.median)}</b></span>
      <span title={live.accelerator === 'NPU' ? 'Jetson AGX Orin' : undefined}>识别设备 <b>{live.accelerator || '—'}</b></span></div>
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

export function Overview({stations, filters, openStation, videoMode = null}) {  const params = {sources: filters.sources.join(','), ...rangeBounds(filters.range)};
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
      <Kpi label="识别中的工位" value={`${stations.filter(s => s.live?.state === 'running').length}/${stations.length}`}/>
    </div>
    <div className="overview-grid">
      <Panel title="工位">
        <div className="station-cards">{rows.map(r => <StationCard key={r.station.id} row={r} feed={feed}
          videoMode={videoMode} onOpen={openStation}/>)}</div>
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

