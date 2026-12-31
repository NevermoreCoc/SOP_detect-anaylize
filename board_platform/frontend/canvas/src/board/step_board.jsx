// Pieces of the station screen: the banner, the list of problems, progress and the details of a step. Steps: accordion.jsx.
import React, {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {clock, END_NAMES, FIELD_NAMES, mmss, progressText, RESULT_NAMES, secs, STEP_STATES, timeOf} from './api.js';
import {Icon} from './icons.jsx';
import {cycleEnd, Problems} from './live_hooks.jsx';
import {fieldOf} from './live_model.js';
import {Photo} from './photo.jsx';

// Size of an element in px; null until it is on the page. Measured once before first paint and kept current by
// ResizeObserver (running `read` on every commit can loop synchronously during rapid viewport resizes).
export function useBox(ref) {
  const [box, setBox] = useState(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const read = () => {
      const width = el.clientWidth, height = el.clientHeight;
      setBox(old => (old && old.width === width && old.height === height ? old : {width, height}));
    };
    read();
    const observer = new ResizeObserver(read);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return box;
}

// banner --------------------------------------------------------------------

function Banner({tone, icon, text, sub, children}) {
  return <section className={`st-hero is-${tone}`} role="status">
    {icon && <span className="st-hero-mark" aria-hidden="true"><Icon name={icon} size="58%"/></span>}
    <div className="st-hero-main"><div className="st-line">{text}</div>
      {sub && <p className="st-hero-sub">{sub}</p>}{children}</div>
  </section>;
}

// Above the steps: the finished cycle's result, or why the screen cannot be trusted. While a cycle runs the current step's
// own row is the instruction, so there is no banner.
export function Hero({phase, step, arranged, last, seenAt, status, now, isAway, titleOf}) {
  const at = seenAt ? `，数据停在 ${timeOf(seenAt, now)}` : '';
  if (phase === 'result') {
    return <section className={`st-hero is-${last.result}`} role="status">
      <div className="st-verdict"><span className="st-hero-mark" aria-hidden="true">
        <Icon name={{ok: 'check', ng: 'cross', review: 'review'}[last.result]} size="62%"/></span><b>{RESULT_NAMES[last.result]}</b></div>
      <div className="st-hero-main"><Problems cycle={last} isAway={isAway} titleOf={titleOf}/>
        <p className="st-hero-sub">本轮结束 · {secs(last.durationS)} · {END_NAMES[last.endReason] || last.endReason} · {
          timeOf(cycleEnd(last), now)} 结束</p></div>
    </section>;
  }
  if (phase === 'running') {
    if (step.now) return null;
    if (step.elsewhere.length) {
      return <Banner tone="wait" icon="clock" text={`等待其它工位完成：${step.elsewhere.join('、')}`}
        sub={arranged.done === arranged.total ? '本屏的步骤已全部完成' : null}/>;
    }
    return <Banner tone="run" icon="play" text="本轮进行中"/>;
  }
  const [tone, icon, text, sub] = {
    loading: ['idle', 'clock', '加载中…'],
    offline: ['lost', 'unlink', `看板服务已断开${at}`, '步骤和画面不是当前状态，连上后自动更新'],
    lost: ['lost', 'unlink', `Orin 数据已中断${at}`, '步骤不是当前状态，恢复上报后自动更新。请检查 Orin 边缘服务和网络'],
    waiting: ['idle', 'clock', '等待 Orin 上报'],
    paused: ['paused', 'pause', '识别已暂停', '暂停期间的操作不会被识别'],
    camera: ['paused', 'unlink', '相机画面中断', '现在的操作不会被识别，请检查相机和网线，恢复后自动继续'],
    ready: ['ready', 'play', '等待开始'],
    stopped: ['paused', status?.state === 'error' ? 'alert' : 'pause', {error: '识别出错', loading: '识别启动中', starting: '识别启动中', connecting: '识别启动中'}[status?.state] ||
      '识别未运行', `现在的操作不会被识别${status?.state === 'error' && status.error ? `：${status.error}` : ''}`],
  }[phase];
  return <Banner tone={tone} icon={icon} text={text} sub={sub}/>;
}

// problems and progress -----------------------------------------------------

export function Alerts({list, limit, numberOf}) {
  const [all, setAll] = useState(false);
  if (!list.length) return null;
  const shown = all ? list : list.slice(0, limit);
  return <section className="st-alerts" aria-label="本轮提醒"><ul>{shown.map(a => <li key={a.key}>
    <span className="st-alert-mark" aria-hidden="true"><Icon name="alert" size="64%"/></span>
    <div><b>{a.kind}{a.name ? `：${numberOf(a.label) ? `第 ${numberOf(a.label)} 步 ` : ''}${a.name}` : ''}</b>{a.away && <span className="st-away">不在本屏</span>}
      {a.text && <p title={a.text}>{a.text}</p>}</div></li>)}</ul>
    {list.length > limit && <button type="button" onClick={() => setAll(!all)}>{all ? '收起' : `另有 ${list.length - limit} 条提醒`}</button>}
  </section>;
}

export function Progress({title, arranged}) {
  const count = f => arranged.shown.filter(n => fieldOf(n) === f).length;
  const failed = count('failed'), confirm = count('confirm');
  return <div className="st-progress">
    <span className="st-progress-num">{title} <b>{arranged.done}</b> / {arranged.total}</span>
    <span className="st-segments" aria-hidden="true">{arranged.groups.map(g => <span key={g.id} style={{flexGrow: g.nodes.length}}>
      {g.nodes.map(n => <i key={n.key} className={`f-${fieldOf(n)}`}/>)}</span>)}</span>
    {failed > 0 && <span className="field-chip f-failed" title={`${failed} 步未完成`}>✕ {failed}<em> 步未完成</em></span>}
    {confirm > 0 && <span className="field-chip f-confirm" title={`${confirm} 步需确认`}>? {confirm}<em> 步需确认</em></span>}
  </div>;
}

export function LastCycle({last, now, onOpen}) {
  return <button type="button" className="st-last" onClick={onOpen} title={`${clock(last.startedAt)} 开始，${timeOf(cycleEnd(last), now)} 结束`}>
    上一轮 <b className={`st-r-${last.result}`}>{{ok: '✓', ng: '✕', review: '?'}[last.result]} {RESULT_NAMES[last.result]}</b>
    <span>{secs(last.durationS)}</span></button>;
}

// Details over the whole screen. Esc, the button or a click beside it closes it.
export function Dialog({label, onClose, children}) {
  const ref = useRef(null);
  useEffect(() => { const el = ref.current; el.showModal(); return () => el.close(); }, []);
  return <dialog ref={ref} className="st-dialog" aria-label={label} onCancel={e => { e.preventDefault(); onClose(); }}
    onClick={e => e.target === ref.current && onClose()}><div>{children}</div></dialog>;
}

export function StepDetail({node, number, kiosk, onClose}) {
  const field = fieldOf(node), frame = node.frame;
  return <Dialog label={`${node.title} 详情`} onClose={onClose}>
    {frame && <Photo key={frame.url} url={frame.url} alt={`${node.title} 关键帧`}/>}
    <div className="st-detail-head"><b>{number ? `第 ${number} 步 ` : ''}{node.title}</b><span className={`field-chip f-${field}`}>{FIELD_NAMES[field]}</span>
      {node.progress && <span className="muted">{progressText(node.progress)}</span>}
      {frame && frame.at !== null && <span className="muted">本轮 {mmss(frame.at)} 拍到</span>}
      {node.code && <span className="muted">工艺编号 {node.code}</span>}
      <button type="button" onClick={onClose}>关闭</button></div>
    {node.need && <p>要求：{node.need}</p>}
    {node.reason && <p className={field === 'failed' ? 'st-reason' : ''}>判断依据：{node.reason}</p>}
    {!node.need && !node.reason && <p className="muted">本轮开始后显示它的要求和判断依据。</p>}
    {!frame && ['done', 'failed', 'confirm'].includes(field) && <p className="muted">这一步没有关键帧。</p>}
    {!kiosk && node.kernelStatus && <p className="muted small">内核状态 {node.kernelStatus} · 显示状态 {STEP_STATES[node.state] || node.state}</p>}
  </Dialog>;
}
