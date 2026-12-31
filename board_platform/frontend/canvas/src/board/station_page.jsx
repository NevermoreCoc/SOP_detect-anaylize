// A 工位现场屏: the camera picture, and beside it the steps by group with the current one lit and a key frame per finished step.
import React, {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {api, mmss, SOURCE_NAMES, stepKey} from './api.js';
import {Notice, save, store, useAwake, useNow, usePoll} from './common.jsx';
import {Icon} from './icons.jsx';
import {arrange, layoutOf} from './layout_model.js';
import {Accordion} from './accordion.jsx';
import {ACCELERATOR_NAMES, LIVE_POLL_MS, Problems, RUNTIME_NAMES, useCycleRecord, useLive, VIDEO_KIND_NAMES,
  videoKindOf} from './live_hooks.jsx';
import {activityOf, closedNodes, currentCycle, cycleFrames, cycleOf, fieldOf, lastSeenAt, linkOf, liveFrames, newestCycle, nodeKey, phaseOf,
  problemSteps, recognitionLabel} from './live_model.js';
import {alertList, currentStep, defaultRatio, FLOW_WIDTH, screenUnit, stagePlan, targetText, withTitles} from './step_board.js';
import {Alerts, Dialog, Hero, LastCycle, Progress, StepDetail, useBox} from './step_board.jsx';

// Height left for the page below the top bar, and the scale of everything on it.
function useScreen(ref, kiosk) {
  const [screen, setScreen] = useState({unit: 1, height: null});
  useLayoutEffect(() => {
    const read = () => {
      const top = kiosk ? 0 : ref.current.getBoundingClientRect().top + window.scrollY;
      const height = Math.max(kiosk ? 0 : 560, window.innerHeight - top - (kiosk ? 0 : 14));
      const unit = window.innerWidth < FLOW_WIDTH ? 0.9 : screenUnit(window.innerWidth, window.innerHeight, kiosk);
      setScreen(old => (old.unit === unit && old.height === height ? old : {unit, height}));
    };
    read();
    window.addEventListener('resize', read);
    return () => window.removeEventListener('resize', read);
  }, [kiosk]);
  return screen;
}

// An endless MJPEG stream: taking the <img> off the page does not close its connection, clearing the address does.
function Picture({imgRef, ...rest}) {
  useEffect(() => { const img = imgRef.current; return () => img.removeAttribute('src'); }, []);
  return <img ref={imgRef} {...rest}/>;
}

// Alerts, results and picked steps belong to one station: switching stations starts from scratch.
export function StationScreen(props) { return <Screen key={props.station.id} {...props}/>; }

function Screen({station, kiosk, videoMode = null, openSetup}) {
  const id = station.id;
  const modeQuery = videoMode ? `?mode=${videoMode}` : '';
  const [status, error, refreshStatus, polledAt] = usePoll(() => api(`/api/board/stations/${id}/live${modeQuery}`),
    [id, videoMode], LIVE_POLL_MS);
  const live = useLive(id, status, polledAt);
  const openedAt = useRef(Date.now());
  const now = Math.max(useNow(), polledAt || 0);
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
    if (!imgRef.current?.naturalWidth && ratio) {
      const flipped = 1 / ratio;
      setRatio(flipped);
      save(`ratio:${id}`, flipped);
    }
    api(`/api/board/stations/${id}/display`, {method: 'POST', body: {rotation: next}})
      .then(() => setRotationError(null))
      .catch(err => {
        setRotation(previous);
        if (!imgRef.current?.naturalWidth && ratio) { setRatio(ratio); save(`ratio:${id}`, ratio); }
        setRotationError(err.message);
      });
  };
  const fastForward = () => {
    api(`/api/board/stations/${id}/playback`, {method: 'POST', body: {action: 'fastForward', seconds: 30}})
      .then(() => { setPlaybackError(null); refreshStatus(); })
      .catch(err => setPlaybackError(err.message));
  };
  const link = linkOf({status, polledAt, error, now, every: LIVE_POLL_MS});
  const stale = link === 'offline' || link === 'lost';
  const seenAt = lastSeenAt(link, status, polledAt);
  const activity = activityOf(status);
  const running = activity === 'running';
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
  const {snapshot: snap, running: cycleRunning} = currentCycle({status, polledAt, link, pushed: live.pushed,
    connected: live.connected, closed: live.closed, now});
  // 上一轮：以最近一次结束事件或心跳为准，再取完整轮记录补上原因；刷新页面后仍能看到哪步不合格。
  const last = useCycleRecord(id, newestCycle(status?.lastCycle, status?.lastStatus?.lastCycle, live.closed));
  const phase = phaseOf({link, activity, running: cycleRunning, last});
  // Orin 上报的实际版本优先；未连接或旧版 Orin 未上报时退回工位文件里的上线指针。
  const deploy = status?.deploy || station.deploy;
  // 本轮还没开始（没有实时快照）时先按工艺列出待执行步骤，避免工位屏上方步骤区空白。
  const recipeSteps = station.steps || [];
  const nodes = snap?.nodes?.length ? snap.nodes : phase === 'result' && last.steps?.length ? closedNodes(last) :
    recipeSteps.map(s => ({...s, state: 'todo'}));
  const layout = layoutOf(station);
  // 每步的关键帧：进行中（含中断前）用 Orin 随做随传的，一轮结束后用轮记录里的；不是这一轮的一律不显示。
  const cycle = cycleOf(status, snap);
  const frames = snap?.nodes?.length ? liveFrames(id, cycle, status?.liveKeyframes, live.frames) : phase === 'result' ? cycleFrames(last) : new Map();
  const arranged = arrange(layout, withTitles(nodes, recipeSteps).map(n => ({...n, key: nodeKey(n), field: fieldOf(n), frame: frames.get(stepKey(n))})));
  const numbers = new Map(arranged.shown.map((n, i) => [nodeKey(n), i + 1]));
  const step = currentStep(phase === 'running' ? snap : null, arranged);
  step.target = targetText(step.targets, step.now, station.targetNames);
  // 数据中断或识别停下时不再给指令，只标出停在哪一步。
  const halted = phase !== 'running' && cycleRunning ? (phase === 'paused' ? '暂停在这一步' : '中断前做到这里') : null;
  const stopped = halted && currentStep(snap, arranged).now;
  const current = (step.now || stopped)?.key || null;
  const all = [...arranged.shown, ...arranged.away];
  const isAway = key => arranged.away.some(n => nodeKey(n) === key);
  const titleOf = (key, name) => all.find(n => nodeKey(n) === key)?.title || name;
  // 结果横幅已写明的步骤不在提醒里重复；数据中断时保留中断前的提醒。
  const told = new Set(phase === 'result' ? problemSteps(last).map(p => p.key.split('@')[0]) : []);
  const alerts = alertList(live.alerts, arranged, told);
  // 点开的内容：某个步骤的 key，或 'last'（上一轮）
  const [picked, setPicked] = useState(null);
  const pickedNode = all.find(n => nodeKey(n) === picked);
  // 换步或来了新报警时关掉详情，不能挡住现在该看的内容。
  useEffect(() => { setPicked(null); }, [current, live.flashAt]);
  const showLast = last && phase !== 'result' ? last : null;
  useEffect(() => { if (!showLast) setPicked(old => (old === 'last' ? null : old)); }, [!showLast]);
  const flash = now - live.flashAt < 4000;
  // 视频流出错（如看板服务重启）后浏览器不会自己重连，隔 3 秒换一个 img 重新取流。
  const [videoTry, setVideoTry] = useState(0);
  const retryTimer = useRef(null);
  useEffect(() => () => clearTimeout(retryTimer.current), []);
  const retryVideo = () => {
    clearTimeout(retryTimer.current);
    retryTimer.current = setTimeout(() => setVideoTry(n => n + 1), 3000);
  };
  const rootRef = useRef(null), stageRef = useRef(null), imgRef = useRef(null);
  const {unit, height} = useScreen(rootRef, kiosk);
  const box = useBox(stageRef);
  // 画面容器按实际画面的宽高比留位置（旋转 90/270 度时对调），记在本机，下次打开不跳动。
  const [ratio, setRatio] = useState(() => store(`ratio:${id}`, null));
  const readRatio = () => {
    const img = imgRef.current;
    if (!img?.naturalWidth) return;
    const natural = img.naturalWidth / img.naturalHeight, shown = cssRotation % 180 ? 1 / natural : natural;
    if (!ratio || Math.abs(shown / ratio - 1) > 0.01) { setRatio(shown); save(`ratio:${id}`, shown); }
  };
  useEffect(readRatio);   // MJPEG 的 load 事件不可靠，页面每秒刷新时顺便核对
  const pictured = useRef(false);
  const awake = useAwake();   // 每路画面占一个连接，页面在后台时不拉流
  const picture = showVideo && link !== 'offline' && awake;
  if (picture) pictured.current = true;
  // 从来没有过画面时不为它占主位置；画面中途断开则保持版面不动。
  const activeRatio = ratio || defaultRatio(rotation);
  const plan = box && stagePlan({...box, unit, ratio: activeRatio,
    video: layout.video === 'main' && !pictured.current ? 'side' : layout.video});
  const flow = Boolean(plan?.mode.startsWith('flow'));
  const px = v => (v ? `${v}px` : undefined);
  const replaying = playback?.kind === 'replay';
  const position = replaying && playback.positionS !== null && playback.positionS !== undefined &&
    `回放 ${mmss(playback.positionS)}`;
  const total = position && playback.durationS ? ` / ${mmss(playback.durationS)}` : '';
  const forward = replay && replaying && <button type="button" onClick={fastForward}
    title="录像回放快进 30 秒，Orin 识别会跟随同一位置">快进 30 秒</button>;
  const facts = [`${deploy.recipe.id} v${deploy.recipe.version} · 绑定 v${deploy.binding.version}`,
    status?.recordSource && SOURCE_NAMES[status.recordSource], `视频：${VIDEO_KIND_NAMES[videoKind]}`,
    layout.video === 'off' && position && position + total,
    video?.mode === 'local' && '画面：本地视频源', video?.mode === 'edge-standby' && '画面：Orin 实时视频（未检测）',
    status?.accelerator && `识别设备：${ACCELERATOR_NAMES[status.accelerator] || status.accelerator}`,
    running && !stale && status?.samplesPerS && `${status.samplesPerS} 帧/秒`].filter(Boolean);
  const elapsed = snap && cycle.start !== null && snap.t >= cycle.start ? snap.t - cycle.start : phase === 'result' ? last.durationS : null;
  const hud = kiosk && layout.video !== 'off';   // full screen: name and state lie on the picture, no top bar
  const sound = <>{live.sound.blocked && <span className="st-blocked">点一下屏幕才会出声</span>}
    <label className="st-toggle"><input type="checkbox" checked={live.sound.on}
      onChange={e => live.sound.change(e.target.checked)}/>提示音</label></>;
  const state = <span className={`st-link s-${stale ? 'lost' : activity}`}><i/>{link === 'offline' ? '看板服务断开' :
    link === 'lost' ? 'Orin 断连' : `${attached ? '已接入' : '未接入'} · ${recognitionLabel(status)}`}
    {link === 'ok' && !live.connected && (live.connected === false || now - openedAt.current > 6000) && ' · 实时通道重连中'}
    {link === 'ok' && !['running', 'paused', 'camera'].includes(activity) && status?.state && status.state !== 'stopped' &&
      `（${RUNTIME_NAMES[status.state] || status.state}）`}</span>;
  const progress = <Progress arranged={arranged} title={stale && cycleRunning ? '中断前' : phase === 'result' ? '上一轮' : '完成'}/>;
  // 全屏时横幅已经说清断连、出错和未运行，不再重复提示；正在放别的画面时仍要说明画面从哪来。
  const bannerSaysIt = hud && !localVideo && !standbyVideo;
  const notices = <>
    {status?.state === 'error' && !(hud && phase === 'stopped') && <Notice tone="danger">实时识别出错：{status.error}</Notice>}
    {status?.state === 'disconnected' && link !== 'offline' && !(bannerSaysIt && phase === 'lost') &&
      <Notice tone="danger">未收到 Orin 数据：{status.error}。{localVideo ? '当前显示本地视频源画面；' : standbyVideo ? '当前显示 Orin 独立实时视频；' : ''}请检查边缘服务、网络和 Orin 的看板接收地址。</Notice>}
    {link === 'ok' && !['running', 'paused', 'camera'].includes(activity) && showVideo && !bannerSaysIt &&
      <Notice>Orin 实时识别未运行（{status.state}），当前只显示视频画面，检测与判定暂停。</Notice>}
    {error && <Notice tone="danger">连不上看板服务，正在重试（{error}）</Notice>}
    {rotationError && <Notice tone="danger">画面旋转保存失败：{rotationError}</Notice>}
    {playbackError && <Notice tone="danger">录像快进失败：{playbackError}</Notice>}
    {station.errors?.length > 0 && <Notice tone="danger">工位配置有问题：{station.errors.join('；')}</Notice>}
  </>;
  return <div ref={rootRef} className={`st-root${kiosk ? ' st-kiosk' : ''}${flow ? ' is-flow' : ''}${flash ? ' flash' : ''}`}
    style={{'--u': `${unit}px`, height: flow ? undefined : px(height)}}>
    {!hud && <header className="st-top">
      <h1>{station.name}</h1>{state}
      <span className="st-facts">{facts.join(' · ')}</span>
      <div className="st-tools">
        {layout.video === 'off' && forward}{sound}
        {!kiosk && openSetup && <button type="button" onClick={() => openSetup(id)}><Icon name="gear" size={18}/>配置本屏</button>}
        {!kiosk && <a className="st-button" href={`#/station/${id}?kiosk=1`} target="_blank" rel="noreferrer">
          <Icon name="fullscreen" size={18}/>全屏工位屏</a>}
      </div>
    </header>}
    {!hud && notices}
    <div ref={stageRef} className={`st-stage st-m-${plan?.mode || 'off'}`}
      style={{'--video-w': px(plan?.videoW), '--video-h': px(plan?.videoH), '--foot': px(plan?.foot), '--ratio': activeRatio}}>
      {layout.video !== 'off' && <section className="st-video" aria-label="画面">
        <div className="st-frame">
          {picture ? <><span className="st-novideo">画面连接中…</span>
            <Picture key={videoTry} imgRef={imgRef} onLoad={readRatio} onError={retryVideo} className={`rot-${cssRotation}`}
              src={`/api/board/stations/${id}/preview.mjpg${modeQuery}`}
              alt={localVideo ? '本地视频源画面' : standbyVideo ? 'Orin 实时视频画面' : '实时画面'}/>
          </> : <span className="st-novideo">{link === 'offline' ? '画面已中断' : !awake ? '页面在后台，画面已暂停' : videoError ? /urlopen|WinError|timed out/i.test(videoError) ? '本机没有这段录像，也连不上 PC 工程端去取' : `本地视频源不可用：${videoError}`
            : videoKind === 'live' && !attached ? '实时视频未接入' : '没有实时画面'}</span>}
          {hud && <div className="st-hud"><h1>{station.name}</h1>{state}{replay && <span className="st-link">{VIDEO_KIND_NAMES.replay}</span>}</div>}
        </div>
        <div className="st-foot">{progress}
          <div className="st-video-tools">{position && <span className="st-position">{position}<em>{total}</em></span>}{forward}
            <button type="button" onClick={rotate} title="顺时针旋转画面 90°，点一次转一次">旋转 {rotation}°</button></div></div>
      </section>}
      <div className="st-side">
        <div className="st-side-head">
          {elapsed !== null && <span>{phase === 'result' ? '上一轮用时' : '本轮用时'}<b>{mmss(elapsed)}</b></span>}
          {arranged.away.length > 0 && <span>另有 {arranged.away.length} 步不在本屏</span>}
          <div className="st-tools">{showLast && <LastCycle last={showLast} now={now} onOpen={() => setPicked('last')}/>}{hud && sound}</div></div>
        {hud && notices}
        {layout.video === 'off' && progress}
        <Hero phase={phase} step={step} arranged={arranged} last={last} seenAt={seenAt} status={status} now={now} isAway={isAway} titleOf={titleOf}/>
        <Alerts list={alerts} limit={kiosk ? 2 : 3}
          numberOf={check => numbers.get(arranged.shown.find(n => n.check === check)?.key)}/>
        <Accordion arranged={arranged} numbers={numbers} current={current} doing={step.doing} target={step.target} halted={halted}
          others={step.others} ratio={activeRatio} unit={unit} flow={flow} stale={stale} onPick={setPicked}/>
      </div>
    </div>
    {pickedNode && <StepDetail key={picked} node={pickedNode} number={numbers.get(picked)} kiosk={kiosk} onClose={() => setPicked(null)}/>}
    {picked === 'last' && showLast && <Dialog label="上一轮" onClose={() => setPicked(null)}>
      <div className="st-detail-head"><b>上一轮{showLast.result === 'ok' ? '合格，没有问题步骤' : '的问题步骤'}</b>
        <button type="button" onClick={() => setPicked(null)}>关闭</button></div>
      <Problems cycle={showLast} isAway={isAway} titleOf={titleOf}/></Dialog>}
  </div>;
}
