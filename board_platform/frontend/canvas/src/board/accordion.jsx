// Step list of the station screen: one card per group. The current group is open, finished ones fold but keep their key
// frames in view. A key frame is always the step's own picture; when there is none, the screen says so.
import React, {useEffect, useRef, useState} from 'react';
import {FIELD_NAMES, mmss} from './api.js';
import {Icon} from './icons.jsx';
import {fieldOf} from './live_model.js';
import {Photo} from './photo.jsx';
import {accordionPlan, stripNodes} from './step_board.js';
import {useBox} from './step_board.jsx';

const FLOW_ROW = 88, NAMED_STRIP = 96;   // folded key frames higher than this carry the step name

const partly = n => n.progress?.[1] > 1 && n.progress[0] > 0 && n.progress[0] < n.progress[1];
// Sign and colour of a step: a step done in part is still "todo" for the kernel.
const lookOf = n => { const field = fieldOf(n); return field === 'todo' && partly(n) ? 'part' : field; };
const SIGNS = {done: <Icon name="check" size="66%"/>, failed: '!', confirm: '?', part: '½'};

// Key frame of a step, or what stands in its place. `call`: the step in hand ('doing' | 'due'); `named`: write the name on it;
// `alone`: nothing near it says which step it is, so an empty place for a missing step names the step;
// `stopped`: recognition is not running.
export function KeyFrame({node, number, call = null, named = false, alone = false, stopped = false, style}) {
  const [gone, setGone] = useState(null);
  const look = lookOf(node), url = node.frame && node.frame.url !== gone ? node.frame.url : null;
  const name = named && <span className="kf-name">{node.title}</span>;
  if (url) {
    return <span className="kf" style={style}><Photo key={url} url={url} alt={`${node.title} 关键帧`} onGone={() => setGone(url)}/>
      {SIGNS[look] && <span className={`kf-sign s-${look}`} aria-hidden="true">{SIGNS[look]}</span>}{name}
      {node.frame.at !== null && <span className="kf-time">{mmss(node.frame.at)}</span>}</span>;
  }
  if (look === 'failed') return <span className="kf is-missing" style={style}><span>{alone && !named ? node.title : '没有识别到'}<br/>无关键帧</span>{name}</span>;
  if (call) return <span className={`kf is-${call}`} style={style}><Icon name={call === 'doing' ? 'dots' : 'play'} size="34%"/></span>;
  if (look === 'active' && !stopped) return <span className="kf is-todo" style={style}><Icon name="dots" size="34%"/>{name}</span>;
  if (look === 'todo' || look === 'active') return <span className="kf is-todo" style={style}><span>{number}</span>{name}</span>;
  return <span className="kf is-none" style={style}><span>无关键帧</span>{name}</span>;
}

// What the row says at its end. `halted`: recognition stopped while the current step was in hand.
function stateText(node, {call, current, halted, ready}) {
  if (halted && (current || fieldOf(node) === 'active')) return halted;
  const field = fieldOf(node), count = partly(node) ? `已做 ${node.progress[0]}/${node.progress[1]}` : null;
  if (call) return field === 'failed' || field === 'confirm' ? `${FIELD_NAMES[field]} · 请处理` : count || (call === 'doing' ? '进行中' : '请执行');
  return count || (ready && field === 'todo' ? '可先做' : FIELD_NAMES[field]);
}

export function Accordion({arranged, numbers, current, doing, target, halted, others, ratio, unit, flow, stale, onPick}) {
  const ref = useRef(null), box = useBox(ref);
  const [picked, setPicked] = useState(() => new Set());
  const toggle = id => setPicked(old => { const next = new Set(old); if (!next.delete(id)) next.add(id); return next; });
  // Groups opened by hand fold again when the work moves on, so the current step never ends up below the edge.
  useEffect(() => { setPicked(old => (old.size ? new Set() : old)); }, [current]);
  const {groups} = arranged;
  const plan = box && box.width > 0 && accordionPlan({height: flow ? Infinity : box.height, groups, current, picked, unit});
  const rowH = plan && (flow ? Math.round(FLOW_ROW * unit) : plan.row);   // a phone page scrolls anyway: compact rows
  const scroll = Boolean(plan?.scroll) && !flow;
  useEffect(() => {
    if (scroll) ref.current.querySelector('.is-now')?.scrollIntoView({block: 'nearest'});
  }, [current, scroll]);
  const ready = new Set(others.map(n => n.key));
  const shape = Math.min(1.5, Math.max(0.75, ratio));   // key frames take the shape of the picture, within reason

  const tiles = (nodes, height) => {
    const {shown, more} = stripNodes(nodes), named = height > NAMED_STRIP * unit;
    return <>{shown.map(n => <button type="button" key={n.key} className="kf-button" onClick={() => onPick(n.key)}
      title={`${n.title}：${stateText(n, {halted, ready: ready.has(n.key)})}`}>
      <KeyFrame node={n} number={numbers.get(n.key)} named={named} alone stopped={Boolean(halted)}/></button>)}
      {more > 0 && <span className="kf is-more">+{more}</span>}</>;
  };
  const row = (n, caption) => {
    const isNow = n.key === current, field = fieldOf(n), call = isNow && !halted ? (doing ? 'doing' : 'due') : null;
    const note = call ? n.need : field === 'failed' || field === 'confirm' ? n.reason : null;
    return <button type="button" key={n.key} className={`ac-row f-${lookOf(n)}${isNow ? ` is-now ${halted ? 'is-halted' : 'is-call'}` : ''}`}
      onClick={() => onPick(n.key)} aria-current={isNow ? 'step' : undefined}>
      <KeyFrame node={n} number={numbers.get(n.key)} call={call} stopped={Boolean(halted)} style={{width: Math.round((rowH - 14 * unit) * shape)}}/>
      <span className="ac-text"><span className="ac-name"><b>{n.title}</b>{call && target && <span className="ac-target">{target}</span>}
        {caption && <span className="ac-caption">{caption}</span>}</span>
        {note && <span className="ac-note">{note}</span>}</span>
      <span className="ac-state">{stateText(n, {call, current: isNow, halted, ready: ready.has(n.key)})}</span></button>;
  };
  const group = (g, i) => {
    const kind = plan.kinds.get(g.id), single = g.nodes.length === 1, [first] = g.nodes;
    const badge = {done: <Icon name="check" size="62%"/>, failed: '!', confirm: '?'}[g.state] || i + 1;
    const title = <><span className="ac-badge" aria-hidden="true">{badge}</span><b className="ac-title">{single ? first.title : g.title}</b></>;
    const count = !single && <em>{g.done}/{g.nodes.length}</em>;
    if (kind === 'now' && single) {
      return <section key={g.id} className="ac-group is-current is-single"><div className="ac-rows">{
        row(first, g.title !== first.title ? g.title : null)}</div></section>;
    }
    if (kind === 'now') {
      const tucked = plan.tuck ? g.nodes.filter(n => n.key !== current && n.field === 'done') : [];
      const rows = tucked.length ? g.nodes.filter(n => !tucked.includes(n)) : g.nodes;
      return <section key={g.id} className={`ac-group is-current g-${g.state}`}><header className="ac-head">{title}{count}</header>
        {tucked.length > 0 && <div className="ac-tuck">{tiles(tucked, 0)}</div>}
        <div className="ac-rows">{rows.map(n => row(n))}</div></section>;
    }
    if (kind === 'row') {
      const shown = first.frame || first.field === 'failed', mini = {height: plan.one, width: Math.round(Math.max(plan.one, 34 * unit) * shape)};
      return <section key={g.id} className={`ac-group g-${g.state}`}><button type="button" className="ac-head" onClick={() => onPick(first.key)}
        style={shown ? {height: plan.one} : undefined}>
        {title}<span className={`ac-state f-${lookOf(first)}`}>{stateText(first, {halted, ready: ready.has(first.key)})}</span>
        {shown && <span className={`ac-mini${plan.one > 60 * unit ? ' is-big' : ''}`}><KeyFrame node={first} number={numbers.get(first.key)} style={mini}/></span>}</button></section>;
    }
    const open = kind === 'grid', mini = kind === 'strip' && !plan.strip;
    return <section key={g.id} className={`ac-group g-${g.state}`}>
      <button type="button" className="ac-head" aria-expanded={open} disabled={groups.length === 1} onClick={() => toggle(g.id)}>{title}{count}
        {mini && <span className="ac-mini">{stripNodes(g.nodes).shown.map(n => <span key={n.key} className={`f-${lookOf(n)}`}><KeyFrame node={n} number={numbers.get(n.key)}/></span>)}</span>}
        {groups.length > 1 && <Icon name="right" className="ac-chevron" size={Math.round(20 * unit)}/>}</button>
      {open && <div className="ac-grid">{g.nodes.map(n => <button type="button" key={n.key} className="kf-button" onClick={() => onPick(n.key)}>
        <KeyFrame node={n} number={numbers.get(n.key)}/><b>{n.title}</b></button>)}</div>}
      {kind === 'strip' && !mini && <div className={`ac-strip${plan.strip > NAMED_STRIP * unit ? ' is-named' : ''}`}>{tiles(g.nodes, plan.strip)}</div>}
      {kind === 'names' && plan.names === 'line' && <p className="ac-names">{g.nodes.map(n => n.title).join('　·　')}</p>}
      {kind === 'names' && plan.names === 'cells' && <div className="ac-cells">{g.nodes.map(n => <button type="button" key={n.key}
        onClick={() => onPick(n.key)}><i>{numbers.get(n.key)}</i><b>{n.title}</b></button>)}</div>}
    </section>;
  };
  const size = plan ? (rowH < 72 * unit ? ' is-low' : rowH < 100 * unit ? ' is-mid' : '') : '';
  return <div ref={ref} className={`ac${size}${stale ? ' is-stale' : ''}${scroll ? ' is-scroll' : ''}`}
    style={plan ? {'--row': `${rowH}px`, '--strip': `${plan.strip}px`} : undefined}>
    {!groups.length && <p className="empty">这块屏还没有步骤：工艺里没有，或都没有分配到本屏。</p>}
    {plan && groups.map(group)}
  </div>;
}
