// Assignment editor of a station screen: which steps it shows, in which groups and order, and where the video goes.
// Steps move by dragging, or by selecting them and using the buttons that appear (keyboard, touch).
import React, {useEffect, useRef, useState} from 'react';
import {api} from './api.js';
import {Icon} from './icons.jsx';
import {addGroup, layoutErrors, layoutOf, moveGroup, removeGroup, renameGroup} from './layout_model.js';
import {fitLayout, layoutKey, orderOf, placeSteps, shiftStep} from './setup_model.js';

const PATHS = {
  camera: 'M4 8h3l2-3h6l2 3h3v11H4zM12 10a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z',
  network: 'M3 7h13v10H3zM16 11l5-3v8l-5-3M6 20h7',
  usb: 'M12 3v14M9 6l3-3 3 3M12 13l-4-2V8M12 15l4-2v-3M12 17a2 2 0 1 0 0 4 2 2 0 0 0 0-4z',
  film: 'M4 5h16v14H4zM8 5v14M16 5v14M4 10h4M4 14h4M16 10h4M16 14h4',
  trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10 11v5M14 11v5',
  undo: 'M9 7L4 12l5 5M4 12h10a6 6 0 0 1 6 6',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  steps: 'M4 6h2M4 12h2M4 18h2M10 6h10M10 12h10M10 18h10',
  tag: 'M4 4h8l8 8-8 8-8-8zM8 8v.1',
};
export const Glyph = ({name, size = 20}) => <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
  strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={PATHS[name]}/></svg>;
const Grip = () => <svg className="su-grip" width="10" height="16" viewBox="0 0 10 16" fill="currentColor" aria-hidden="true">
  {[2, 8, 14].flatMap(y => [2, 8].map(x => <circle key={`${x}-${y}`} cx={x} cy={y} r="1.5"/>))}</svg>;

const VIDEO_PLACES = [['main', '画面为主', '左边大画面，右边按分组展开步骤'], ['side', '画面在侧边', '左边小画面，步骤占更多地方'],
  ['off', '不显示画面', '只有步骤和关键帧']];

// Schematic of the station screen (picture, progress strip, groups: folded, current, folded), only to tell the three apart.
function PlaceSketch({place}) {
  const [x, w] = {main: [60, 31], side: [40, 51], off: [18, 60]}[place], video = {main: 50, side: 30}[place];
  const shots = Math.floor((w - 4) / 7);
  return <svg className="su-sketch" viewBox="0 0 96 60" aria-hidden="true"><rect className="su-sk-frame" x="1" y="1" width="94" height="58" rx="6"/>
    {video && <><rect className="su-sk-video" x="5" y="5" width={video} height={place === 'main' ? 43 : 26} rx="2.5"/>
      <path className="su-sk-play" d={`M${5 + video / 2 - 3} ${place === 'main' ? 22 : 14}l7 4-7 4z`}/>
      <rect className="su-sk-info" x="5" y={place === 'main' ? 51 : 34} width={video} height="3" rx="1.5"/></>}
    <rect className="su-sk-step" x={x} y="5" width={w} height="11" rx="2"/>
    {Array.from({length: shots}, (_, i) => <rect key={i} className="su-sk-shot" x={x + 2 + i * 7} y="8" width="5.5" height="5.5" rx="1"/>)}
    <rect className="su-sk-hero" x={x} y="18" width={w} height="23" rx="2"/>
    <rect className="su-sk-now" x={x + 2} y="27" width={w - 4} height="11" rx="1.5"/>
    <rect className="su-sk-step" x={x} y="43" width={w} height="5" rx="1.5"/><rect className="su-sk-step" x={x} y="50" width={w} height="5" rx="1.5"/></svg>;
}

// Rough look of the screen. groups: [{title, steps: number}].
export function ScreenPreview({name, line, groups, video = 'main', empty = '没有要显示的工步'}) {
  const shown = groups.filter(g => g.steps);
  return <div className={`su-preview v-${video}`} role="img" aria-label={`工位屏示意：${name || '未命名工位'}，${shown.length} 个分组`}>
    <div className="su-pv-head"><b>{name || '工位名称'}</b><span>{line}</span></div>
    <div className="su-pv-body">
      {video !== 'off' && <div className="su-pv-video"><Icon name="play" size={18}/>画面</div>}
      {video !== 'off' && <div className="su-pv-info">进度</div>}
      <div className="su-pv-groups">{shown.map((g, i) => <div key={i} className="su-pv-group"><span>{g.title}</span>
        <em>{g.steps} 步</em></div>)}
        {!shown.length && <p>{empty}</p>}</div>
    </div>
  </div>;
}

// Draft of the assignment. The station is polled every 10 s: a clean draft follows it, an edited one is never overwritten.
export function useLayoutDraft(station, reload) {
  const saved = layoutOf(station), checks = [...new Set((station.steps || []).map(s => s.check))];
  const [base, setBase] = useState(saved);
  const [draft, setDraft] = useState(saved);
  const [past, setPast] = useState([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);     // {tone: 'bad' | 'good' | 'warn', text}
  const dirty = layoutKey(draft) !== layoutKey(base);
  const savedKey = `${layoutKey(saved)}${saved.custom}${checks.join()}`;
  useEffect(() => {
    if (savedKey === `${layoutKey(base)}${base.custom}${checks.join()}` && !dirty) return;
    if (!dirty) { setDraft(saved); setPast([]); }
    else if (layoutKey(saved) !== layoutKey(base)) {
      setDraft(d => fitLayout(d, checks));
      setPast([]);
      setNotice({tone: 'warn', text: '这个工位的工艺或分配刚变过。你没保存的改动还在，保存后以你的为准。'});
    }
    setBase(saved);
  }, [savedKey]);
  // `tag` joins a run of small edits (typing a name) into one undo step.
  const edit = (next, tag = null) => {
    if (busy || next === draft) return;
    setPast(p => (tag && p.at(-1)?.tag === tag ? p : [...p, {layout: draft, tag}].slice(-50)));
    setDraft(next);
    setNotice(null);
  };
  const undo = () => { setDraft(past.at(-1).layout); setPast(past.slice(0, -1)); setNotice(null); };
  const discard = () => { setDraft(base); setPast([]); setNotice(null); };
  const send = async (body, text) => {
    setBusy(true);
    setNotice(null);
    try {
      const result = await api(`/api/board/stations/${station.id}/layout`, {method: 'POST', body});
      setBase(result);
      setDraft(result);
      setPast([]);
      setNotice({tone: 'good', text});
      await reload();
    } catch (error) { setNotice({tone: 'bad', text: `没有保存：${error.message}`}); }
    setBusy(false);
  };
  return {draft, dirty, busy, notice, custom: base.custom, canUndo: past.length > 0, edit, undo, discard,
    save: () => send({video: draft.video, groups: draft.groups, hidden: draft.hidden}, '已保存，工位屏 10 秒内更新。'),
    reset: () => send({reset: true}, '已恢复按工序分组。')};
}

function StepChip({step, number, selected, moving, edge, onToggle, onDragStart, onDragEnd}) {
  return <div className={`su-step${selected ? ' on' : ''}${moving ? ' moving' : ''}${edge ? ` edge-${edge}` : ''}`} data-step={step.check}
    role="button" tabIndex={0} aria-pressed={selected} draggable title={`${step.title}（${step.from}）：拖动，或点一下再选去处`}
    onClick={onToggle} onDragStart={onDragStart} onDragEnd={onDragEnd}
    onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onToggle(); } }}>
    <Grip/><b className="su-step-no">{selected ? <Icon name="check" size={15}/> : number ?? '–'}</b>
    <span className="su-step-text"><b>{step.title}</b><small>{step.from}</small></span></div>;
}

export function LayoutEditor({station, state, onReset}) {
  const {draft, edit, busy} = state;
  const [selected, setSelected] = useState([]);   // the last one carries the move buttons
  const [moving, setMoving] = useState([]);
  const [over, setOver] = useState(null);         // {group, before}
  const [said, setSaid] = useState('');
  const root = useRef(null), focusNext = useRef(null);
  const steps = new Map((station.steps || []).map(s => [s.check, {check: s.check, title: s.title || s.name,
    from: [s.name.endsWith(s.title) ? s.name.slice(0, -s.title.length).trim() : '', s.cardTitle].filter(Boolean).join(' · ')}]));
  const picked = selected.filter(c => steps.has(c));
  const numbers = new Map(draft.groups.flatMap(g => g.steps).map((c, i) => [c, i + 1]));
  const problems = layoutErrors(draft);
  useEffect(() => {
    if (!focusNext.current) return;
    const wanted = focusNext.current.map(q => root.current?.querySelector(q)).find(n => n && !n.disabled);
    focusNext.current = null;
    wanted?.focus();
    if (wanted?.tagName === 'INPUT') wanted.select();
  });
  const chipQuery = check => `[data-step="${CSS.escape(check)}"]`;
  const titleOf = (layout, id) => (id === null ? '不在本屏显示' : layout.groups.find(g => g.id === id).title || '未命名分组');
  const nameOf = checks => (checks.length === 1 ? `“${steps.get(checks[0]).title}”` : `${checks.length} 个工步`);

  const toggle = check => { if (!busy) setSelected(picked.includes(check) ? picked.filter(c => c !== check) : [...picked, check]); };
  const put = (checks, group, before = null) => {
    let next = draft, id = group;
    if (group === '+') { next = addGroup(draft); id = next.groups.at(-1).id; }
    next = placeSteps(next, checks, id, before);
    if (layoutKey(next) !== layoutKey(draft)) edit(next);
    setSelected([]);
    focusNext.current = [group === '+' ? `[data-title="${id}"]` : chipQuery(checks[0])];
    setSaid(`${nameOf(checks)}已移到“${titleOf(next, id)}”`);
  };
  const shift = by => {
    const next = shiftStep(draft, picked[0], by);
    edit(next);
    focusNext.current = by < 0 ? ['[data-act="back"]', '[data-act="on"]'] : ['[data-act="on"]', '[data-act="back"]'];
    const at = next.groups.find(g => g.steps.includes(picked[0]));
    setSaid(`${nameOf(picked)}现在在“${at.title}”第 ${at.steps.indexOf(picked[0]) + 1} 个`);
  };
  const newGroup = () => {
    const next = addGroup(draft), id = next.groups.at(-1).id;
    edit(next);
    focusNext.current = [`[data-title="${id}"]`];
  };
  const dropGroup = g => {
    edit(removeGroup(draft, g.id));
    focusNext.current = ['[data-act="new-group"]'];
    setSaid(`已删除分组“${g.title}”${g.steps.length ? `，${g.steps.length} 个工步移到“不在本屏显示”` : ''}`);
  };
  const orderGroup = (id, by) => {
    edit(moveGroup(draft, id, by));
    const q = d => `[data-order="${CSS.escape(id)}${d}"]`;
    focusNext.current = [q(by), q(-by)];
  };

  // Dragging. State changes wait a tick: changing the page inside dragstart cancels the drag in Chrome.
  const startDrag = check => e => {
    if (busy) { e.preventDefault(); return; }
    const all = picked.includes(check) ? orderOf(draft).filter(c => picked.includes(c)) : [check];
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', check);
    setTimeout(() => setMoving(all));
  };
  const endDrag = () => { setMoving([]); setOver(null); };
  // The step the pointer is in front of, in reading order.
  const beforeAt = e => {
    for (const chip of e.currentTarget.querySelectorAll('[data-step]')) {
      const r = chip.getBoundingClientRect();
      if (e.clientY < r.top || (e.clientY <= r.bottom && e.clientX < r.left + r.width / 2)) return chip.dataset.step;
    }
    return null;
  };
  const zone = (group, ordered = false) => ({
    onDragOver: e => {
      if (!moving.length) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      const before = ordered ? beforeAt(e) : null;
      if (over?.group !== group || over.before !== before) setOver({group, before});
    },
    onDragLeave: e => { if (!e.currentTarget.contains(e.relatedTarget)) setOver(null); },
    onDrop: e => {
      if (!moving.length) return;
      e.preventDefault();
      put(moving, group, ordered ? beforeAt(e) : null);
      endDrag();
    },
  });
  const lit = group => (over && over.group === group ? ' over' : moving.length ? ' droppable' : '');

  const mover = () => {
    const single = picked.length === 1 && !draft.hidden.includes(picked[0]), at = numbers.get(picked[0]);
    const home = draft.groups.find(g => picked.every(c => g.steps.includes(c)))?.id;
    const first = single && draft.groups[0].steps[0] === picked[0];
    const last = single && draft.groups.at(-1).steps.at(-1) === picked[0];
    return <div className="su-mover" key="mover" role="group" aria-label={`移动${nameOf(picked)}`}
      onKeyDown={e => { if (e.key === 'Escape') { focusNext.current = [chipQuery(picked.at(-1))]; setSelected([]); } }}>
      <div className="su-mover-head"><b>已选 {nameOf(picked)}</b><span>{picked.length === 1 ? '可以继续点其他工步，一起移动' : '按现在的先后一起移动'}</span>
        <button className="ghost" onClick={() => { focusNext.current = [chipQuery(picked.at(-1))]; setSelected([]); }}>取消选择</button></div>
      {single && <div className="su-mover-row"><span>顺序</span>
        <button data-act="back" disabled={first} onClick={() => shift(-1)}><Icon name="left" size={16}/>往前</button>
        <button data-act="on" disabled={last} onClick={() => shift(1)}>往后<Icon name="right" size={16}/></button>
        <span className="su-dim">现在是第 {at} 步</span></div>}
      <div className="su-mover-row"><span>移到</span>{draft.groups.map((g, i) => g.id !== home && <button key={g.id}
        onClick={() => put(picked, g.id)}><i>{i + 1}</i>{g.title || '未命名分组'}</button>)}
        <button onClick={() => put(picked, '+')}><Icon name="plus" size={16}/>新分组</button>
        {!picked.every(c => draft.hidden.includes(c)) && <button onClick={() => put(picked, null)}>
          <Icon name="eyeOff" size={16}/>不在本屏显示</button>}</div>
    </div>;
  };
  const chips = (list, group) => list.filter(c => steps.has(c)).flatMap((c, i, all) => {
    const edge = over?.group === group && group !== null ? (over.before === c ? 'before' :
      over.before === null && i === all.length - 1 ? 'after' : null) : null;
    const chip = <StepChip key={c} step={steps.get(c)} number={numbers.get(c)} selected={picked.includes(c)} edge={edge}
      moving={moving.includes(c)} onToggle={() => toggle(c)} onDragStart={startDrag(c)} onDragEnd={endDrag}/>;
    return picked.at(-1) === c && !moving.length ? [chip, mover()] : [chip];   // right after the chip in tab order; shown at the bottom
  });

  return <div className={`su-editor${picked.length ? ' picking' : ''}`} ref={root}>
    <p className="su-sr" aria-live="polite">{said}</p>
    <div className="su-editor-main">
      <fieldset className="su-places" disabled={busy}><legend>画面放在哪</legend>{VIDEO_PLACES.map(([id, name, hint]) =>
        <label key={id} className={`su-place${draft.video === id ? ' on' : ''}`}><input type="radio" name="su-video" checked={draft.video === id}
          onChange={() => edit({...draft, video: id})}/><PlaceSketch place={id}/><span><b>{name}</b><small>{hint}</small></span></label>)}</fieldset>
      <div className="su-list-head"><h2>本屏显示的工步 <em>{numbers.size} / {steps.size}</em></h2>
        <span className="su-dim">拖动工步换位置；也可以点选一个或几个，再点要去的分组</span></div>
      <div className="su-groups">{draft.groups.map((g, i) => <section key={g.id} className={`su-group${lit(g.id)}`} {...zone(g.id, true)}
        style={{'--n': Math.min(Math.max(g.steps.length, 1), 6)}}
        aria-label={`分组 ${i + 1} ${g.title}`}>
        <div className="su-group-head"><span className="su-badge">{i + 1}</span>
          <input data-title={g.id} aria-label={`分组 ${i + 1} 的名称`} value={g.title} maxLength={40} disabled={busy} placeholder="分组名称"
            aria-invalid={!g.title.trim()} onChange={e => edit(renameGroup(draft, g.id, e.target.value), `name:${g.id}`)}/>
          <div className="su-group-tools">
            <button className="su-tool" data-order={`${g.id}-1`} disabled={busy || i === 0} aria-label={`分组“${g.title}”往前排`} title="分组往前排"
              onClick={() => orderGroup(g.id, -1)}><Icon name="left" size={16}/></button>
            <button className="su-tool" data-order={`${g.id}1`} disabled={busy || i === draft.groups.length - 1} aria-label={`分组“${g.title}”往后排`}
              title="分组往后排" onClick={() => orderGroup(g.id, 1)}><Icon name="right" size={16}/></button>
            <button className="su-tool" disabled={busy} aria-label={`删除分组“${g.title}”，工步移到不在本屏显示`}
              title="删除分组，里面的工步移到“不在本屏显示”" onClick={() => dropGroup(g)}><Glyph name="trash" size={16}/></button></div>
        </div>
        <div className="su-steps">{chips(g.steps, g.id)}
          {!g.steps.length && <div className="su-hollow">把工步拖到这里；空分组不会显示</div>}</div>
      </section>)}
        <button className={`su-new-group${lit('+')}`} data-act="new-group" disabled={busy} onClick={newGroup} {...zone('+')}>
          <Icon name="plus" size={18}/>{moving.length ? '放到新分组' : '新增分组'}</button></div>
    </div>
    <aside className="su-editor-side">
      <section className={`su-away${lit(null)}`} {...zone(null)} aria-label="不在本屏显示的工步">
        <h2><Icon name="eyeOff" size={18}/>不在本屏显示 <em>{draft.hidden.length}</em></h2>
        <p className="su-dim">Orin 仍然判定这些工步，出错时本屏照样提醒。</p>
        <div className="su-steps">{chips(draft.hidden, null)}
          {!draft.hidden.length && <div className="su-hollow">由别的工位负责的工步，拖到这里</div>}</div>
      </section>
      <section className="su-card su-preview-card"><h2>工位屏示意</h2><ScreenPreview name={station.name} line={station.line} video={draft.video}
        groups={draft.groups.map(g => ({title: g.title || '未命名分组', steps: g.steps.length}))}/></section>
    </aside>
    <SaveBar state={state} problems={problems} saveText="保存工步分配">
      <button className="ghost" disabled={busy || !state.canUndo} onClick={state.undo}><Glyph name="undo" size={16}/>撤销一步</button>
      <button className="ghost" disabled={busy || (!state.custom && !state.dirty)} onClick={onReset}>恢复按工序分组</button>
    </SaveBar>
  </div>;
}

// Bottom bar shared by both tabs: what is unsaved, what blocks saving, what the server answered.
export function SaveBar({state, problems = [], saveText, children}) {
  const {dirty, busy, notice, save, discard} = state;
  const [tone, text] = busy ? ['', '正在保存…'] : dirty && problems.length ? ['bad', `还不能保存：${problems.join('；')}`] :
    notice ? [notice.tone, notice.text] : dirty ? ['warn', '有改动还没保存'] : ['', '没有未保存的改动'];
  const icon = {bad: 'alert', good: 'check', warn: 'alert'}[tone];
  return <div className={`su-bar${tone ? ` t-${tone}` : ''}`}><div className="su-bar-text" role="status">{icon && <Icon name={icon} size={18}/>}{text}</div>
    <div className="su-bar-tools">{children}
      <button className="ghost" disabled={busy || !dirty} onClick={discard}>放弃改动</button>
      <button className="primary" disabled={busy || !dirty || problems.length > 0} onClick={save}>{busy ? '保存中…' : saveText}</button></div></div>;
}
