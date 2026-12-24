// B 多工位总览: every station at a glance, plus the numbers of the chosen period.
import React, {useEffect, useRef, useState} from 'react';
import {api, clock, END_NAMES, FIELD_NAMES, ISSUE_NAMES, mmss, pct, query, rangeBounds, RANGES, RESULT_NAMES, secs,
  SOURCE_NAMES, timeOf} from './api.js';
import {Kpi, Notice, Panel, ResultChip, useNow, usePoll, useStationEvents} from './common.jsx';
import {Icon} from './icons.jsx';
import {OVERVIEW_POLL_MS, VIDEO_KIND_NAMES, videoKindOf} from './live_hooks.jsx';
import {fieldOf, linkOf, nodeKey, recognitionLabel} from './live_model.js';
import {CountBars, DurationBars, OutputBars, RateArea, RateSpark, ResultLegend, SplitBar, useWidth} from './overview_charts.jsx';
import {alignTrend, cardColumns, cardView, forgetIssues, MAX_STREAMS, reminderOf, remindersBetween, untold,
  windowTrend} from './overview_model.js';

const NO_CYCLES = {cycles: 0, ok: 0, ng: 0, pending: 0, compliance: null};
const MANY_POLL_MS = 5000, CHART_H = 236, RECENT_SQUARES = 12;
const GLYPHS = {ok: '✓', ng: '✕', review: '?'};
const iconOf = v => (v.link !== 'ok' ? 'unlink' : v.activity === 'error' ? 'cross' : v.activity === 'camera' ? 'unlink' : v.activity !== 'running' ? 'pause' :
  v.issues.length ? 'alert' : 'play');

function State({view}) {
  return <span className={`ov-state tone-${view.tone}`}><Icon name={iconOf(view)} size={13}/>{view.badge}</span>;
}

// live ----------------------------------------------------------------------

function StationStream({id, onEvent, onConnected}) {
  const connected = useStationEvents(id, e => onEvent(id, e));
  useEffect(() => onConnected(id, connected), [connected]);
  return null;
}

// What every station is doing now. A few stations push their events; with more, polling alone has to do.
function useStationsNow(stations) {
  const streaming = stations.length <= MAX_STREAMS, every = streaming ? OVERVIEW_POLL_MS : MANY_POLL_MS;
  const [data, error, , polledAt] = usePoll(() => api('/api/board/stations'), [every], every);
  const [streams, setStreams] = useState({}), [reminders, setReminders] = useState([]);
  const patch = (id, change) => setStreams(s => ({...s, [id]: {...s[id], ...change}}));
  const told = useRef({}), starts = useRef({}), before = useRef({});
  const toldOf = id => (told.current[id] = told.current[id] || new Set());
  const remind = (id, all) => {
    const items = untold(toldOf(id), all);
    if (items.length) setReminders(list => [...items.map((r, n) => ({...r, station: id, at: Date.now(),
      key: `${id}-${Date.now()}-${n}`})), ...list].slice(0, 50));
  };
  const onEvent = (id, e) => {
    if (e.type === 'state') patch(id, {pushed: {data: e, at: Date.now()}});
    if (e.type === 'cycle_started' || e.type === 'cycle_discarded') patch(id, {pushed: null});
    if (e.type === 'cycle_started') { forgetIssues(toldOf(id)); starts.current[id] = null; }
    if (e.type === 'cycle_closed') patch(id, {pushed: null, closed: {...e, at: Date.now()}});
    remind(id, [reminderOf(e)].filter(Boolean));
  };
  // Polls are compared even while events arrive: they fill in what a broken or sleeping stream missed.
  useEffect(() => {
    if (!data) return;
    for (const s of data.stations) {
      const start = s.live?.cycle?.state === 'running' ? s.live.cycle.start : undefined;
      if (start !== undefined && start !== starts.current[s.id]) {
        if (starts.current[s.id] !== null) forgetIssues(toldOf(s.id));   // null: the event has already done it
        starts.current[s.id] = start;
      }
      remind(s.id, remindersBetween(before.current[s.id], s.live));
      before.current[s.id] = s.live;
    }
  }, [data]);
  const feeds = streaming && stations.map(s => <StationStream key={s.id} id={s.id} onEvent={onEvent}
    onConnected={(id, connected) => patch(id, {connected})}/>);
  return {list: data?.stations, polledAt, error, every, streams: streaming ? streams : {}, reminders, feeds};
}

// Heartbeats carry only the result of a finished cycle; the steps come from its record once it is uploaded.
function Reminders({items, names, recent, openPage}) {
  const [open, setOpen] = useState(false);
  if (!items.length) return null;
  const problemsOf = r => (r.cycle && !r.text.includes('问题步骤') && recent.find(c => c.id === r.cycle)?.problems) || [];
  const full = r => (problemsOf(r).length ? `${r.text}。问题步骤：${problemsOf(r).join('、')}` : r.text);
  const shown = open ? items : items.slice(0, 2);
  return <section className={`ov-reminders${open ? ' is-open' : ''}`} aria-label="实时提醒">
    <b className="ov-reminders-title"><Icon name="alert" size={18}/>实时提醒</b>
    <ul aria-live="polite">{shown.map(r => <li key={r.key}><time>{timeOf(r.at)}</time><b>{names[r.station] || r.station}</b>
      {r.kind !== 'issue' && <ResultChip result={r.kind}/>}<span className="ov-reminder-text" title={full(r)}>{full(r)}</span>
      {r.cycle && <button className="link" onClick={() => openPage('cycles', {station: r.station, cycle: r.cycle})}>查看</button>}</li>)}</ul>
    {items.length > 2 && <button className="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '收起' : `全部 ${items.length} 条`}</button>}
  </section>;
}

// headline ------------------------------------------------------------------

function Headline({data, filters, stale, views, names, openStation, openPage}) {
  const t = data?.totals || NO_CYCLES, judged = t.ok + t.ng, has = t.compliance !== null;
  const top = data?.stepRanking.find(s => s.failed), rows = data?.stations || [];
  const pending = rows.filter(r => r.totals.pending).sort((a, b) => b.totals.pending - a.totals.pending);
  const online = views.filter(v => v.link === 'ok').length, lost = views.filter(v => v.link === 'lost').length;
  const count = (label, test) => { const n = views.filter(test).length; return n ? `${label} ${n}` : null; };
  const live = [count('识别中', v => v.link === 'ok' && v.activity === 'running'), count('暂停', v => v.link === 'ok' && v.activity === 'paused'),
    count('出错', v => v.link === 'ok' && v.activity === 'error'), count('相机中断', v => v.link === 'ok' && v.activity === 'camera'), count('断连', v => v.link === 'lost'),
    count('未连接', v => v.link === 'waiting')].filter(Boolean).join(' · ');
  const dim = stale ? 'is-stale' : '';
  return <div className="ov-top">
    <section className={`ov-hero ${dim}`} aria-label="合规率">
      <div className="ov-hero-label">合规率（按轮）<span>{RANGES[filters.range]} · {SOURCE_NAMES[filters.sources[0]]}</span></div>
      <div className={`ov-hero-value${has ? '' : ' is-empty'}`}>{!data ? '—' : has ? <>{(t.compliance * 100).toFixed(1)}<em>%</em></> : '暂无数据'}</div>
      <div className="ov-hero-meter"><i style={{width: `${(t.compliance || 0) * 100}%`}}/></div>
      <div className="ov-hero-sub">{!data ? '加载中…' : !t.cycles ? '所选时段还没有轮' : <>
        <span>合格 {t.ok} / 已判定 {judged} 轮</span><span>共 {t.cycles} 轮</span></>}</div>
    </section>
    <div className={`ov-kpis ${dim}`}>
      <Kpi label="产量" icon="cycles" value={data ? <>{t.cycles}<small> 轮</small></> : '—'} sub={t.cycles ? `合格 ${t.ok}` : '所选时段没有轮'}>
        {t.cycles > 0 && <SplitBar totals={t}/>}</Kpi>
      <Kpi label="不合格" icon="cross" tone={t.ng ? 'bad' : null} value={data ? <>{t.ng}<small> 轮</small></> : '—'}
        sub={judged ? `占已判定 ${pct(t.ng / judged)}` : '—'}>
        {top && <button className="link ov-kpi-link" onClick={() => openPage('cycles', {station: top.station, check: top.check, results: 'ng'})}
          title={`查看「${top.name}」不合格的轮`}>最多：「{top.name}」<Icon name="right" size={14}/></button>}</Kpi>
      <Kpi label="待复核" icon="review" tone={t.pending ? 'warn' : null} value={data ? <>{t.pending}<small> 轮</small></> : '—'} sub="不计入合规率">
        {pending[0] && <button className="link ov-kpi-link" onClick={() => openPage('cycles', {station: pending[0].station.id, results: 'review'})}
          title={`查看「${pending[0].station.name}」待复核的轮`}>{pending.length > 1 ? `最多：${pending[0].station.name}` : '查看这些轮'}
          <Icon name="right" size={14}/></button>}</Kpi>
    </div>
    <div className="ov-kpis ov-kpi-live">
      <Kpi label="在线工位" icon="station" tone={lost ? 'bad' : null} value={<>{online}<small> / {views.length}</small></>} sub={live}>
        <div className="ov-lamps">{views.map(v => <button key={v.id} className={`ov-lamp tone-${v.tone}`} onClick={() => openStation(v.id)}
          title={`${names[v.id]}：${v.badge}`} aria-label={`${names[v.id]}：${v.badge}，进入工位屏`}><Icon name={iconOf(v)} size={13}/></button>)}</div>
      </Kpi>
    </div>
  </div>;
}

// stations ------------------------------------------------------------------

function StationCard({station, view, row, problems, videoMode, stale, now, openStation, openSetup, openPage}) {
  const live = station.live || {}, totals = row?.totals || NO_CYCLES;
  const attached = videoMode === 'live' ? live.attachedLive : videoMode === 'replay' ? live.attachedReplay : live.attached;
  const old = view.link === 'lost' || view.link === 'offline';
  const recent = (row?.recent || []).slice(-RECENT_SQUARES), last = row?.lastCycle;
  return <article className={`ov-card tone-${view.tone}`} aria-label={station.name}>
    <header className="ov-card-head">
      <div><h3 title={station.name}>{station.name}</h3>
        <p>{[station.line, `${new Set((station.steps || []).map(s => s.check)).size} 个工步`].filter(Boolean).join(' · ')}</p></div>
      <State view={view}/>
      <p className="ov-card-link">{view.link === 'offline' ? '视频和识别状态未知' : <>{attached ? '视频已接入' : '视频未接入'} · {recognitionLabel(live)} · {VIDEO_KIND_NAMES[videoMode || videoKindOf(station)]}
        {live.accelerator && <span title={live.accelerator === 'NPU' ? 'Jetson AGX Orin' : undefined}> · {live.accelerator}</span>}</>}</p>
    </header>
    <div className={`ov-now${old ? ' is-old' : ''}`}>
      <div className="ov-now-line">{view.stepKind && <span>{view.stepKind}</span>}<b title={view.title}>{view.title}</b></div>
      {view.nodes.length > 0 ? <>
        <div className="ov-steps" role="img" aria-label={`本轮完成 ${view.done}/${view.nodes.length} 步`}>{view.nodes.map(n =>
          <i key={nodeKey(n)} className={`f-${fieldOf(n)}`} title={`${n.name}：${FIELD_NAMES[fieldOf(n)]}`}/>)}</div>
        <div className="ov-now-foot"><span>本轮 <b>{view.done}/{view.nodes.length}</b> 步</span>
          {view.seenAt ? <span>数据停在 {timeOf(view.seenAt, now)}</span> : view.elapsedS !== null && <span>已用 {mmss(view.elapsedS)}</span>}</div>
      </> : view.link === 'ok' && view.activity === 'running' && last ? <p className="ov-now-last">上一轮 <ResultChip result={last.effective}/>
        {problems?.length > 0 && <span title={problems.join('、')}>{problems.join('、')}</span>}</p> : view.seenAt ? <p>数据停在 {timeOf(view.seenAt, now)}</p> : null}
      {view.sub && <p className={view.issues.length ? 'ov-now-issue' : undefined} title={view.sub}>{view.sub}</p>}
    </div>
    <div className={`ov-card-data${stale ? ' is-stale' : ''}`}>
      <dl className="ov-nums">
        <div><dt>合规率</dt><dd className="big">{pct(totals.compliance)}</dd><dd>{totals.ok + totals.ng ? `${totals.ok} / ${totals.ok + totals.ng} 轮` : '暂无数据'}</dd></div>
        <div><dt>产量</dt><dd className="big">{row ? totals.cycles : '—'}</dd><dd>{totals.pending ? `待复核 ${totals.pending}` : '轮'}</dd></div>
        <div><dt>用时中位</dt><dd className="big">{mmss(row?.cycleDuration.median)}</dd><dd>分:秒</dd></div>
      </dl>
      <div className="ov-recent"><span className="ov-recent-label">{recent.length ? `最近 ${recent.length} 轮` : '所选时段还没有轮'}
        {last && <em>上一轮 {clock(last.startedAt)} · {mmss(last.durationS)}</em>}</span>
        <div className="ov-squares">{recent.map(c => {
          const text = `${clock(c.startedAt)} ${RESULT_NAMES[c.effective]}，用时 ${secs(c.durationS)}`;
          return <button key={c.id} className={`r-${c.effective}`} title={text} aria-label={`${text}，查看这一轮`}
            onClick={() => openPage('cycles', {station: station.id, cycle: c.id})}>{GLYPHS[c.effective]}</button>;
        })}{Array.from({length: RECENT_SQUARES - recent.length}, (_, i) => <i key={i}/>)}</div></div>
    </div>
    <footer className="ov-card-foot"><button className="ov-enter" onClick={() => openStation(station.id)}><Icon name="fullscreen" size={16}/>进入工位屏</button>
      <button className="ghost" onClick={() => openSetup(station.id)}><Icon name="gear" size={16}/>配置</button></footer>
  </article>;
}

function Stations({list, views, rows, latest, openSetup, ...rest}) {
  const [ref, width] = useWidth(), few = list.length <= 3, {cols, span} = cardColumns(list.length, width);
  const byId = Object.fromEntries(rows.map(r => [r.station.id, r]));
  return <section className="ov-section">
    <header className="ov-section-head"><h2>工位<span>{list.length} 个</span></h2>
      <button className="primary" onClick={() => openSetup()}><Icon name="plus" size={17}/>添加工位</button></header>
    <div ref={ref} className={`ov-cards${few ? ` n${list.length}` : ''}`}
      style={few ? undefined : {gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`}}>
      {list.map((s, i) => <StationCard key={s.id} station={s} view={views[i]} row={byId[s.id]} openSetup={openSetup} {...rest}
        problems={latest.find(c => c.id === byId[s.id]?.lastCycle?.id)?.problems}/>)}
      <button className={`ov-add${!few && span === cols ? ' is-strip' : ''}`} style={few ? undefined : {gridColumn: `span ${span}`}} onClick={() => openSetup()}><span className="ov-add-mark"><Icon name="plus" size={26}/></span><b>添加工位</b>
        <span>填写名称和产线，选择工艺和视频来源，再安排这块屏显示哪些工步</span></button>
    </div>
  </section>;
}

function FirstStation({openSetup}) {
  const steps = [['station', '填写工位', '名称和所属产线'], ['cycles', '选择工艺', '用哪个工艺版本，看实时视频还是录像'],
    ['chart', '安排工步', '这块屏显示哪些工步、怎样分组']];
  return <section className="ov-first">
    <div><h2>先添加一个工位</h2><p>添加后，这里会显示它的实时步骤、合规率、产量和不合格步骤。</p>
      <button onClick={() => openSetup()}><Icon name="plus" size={18}/>添加工位</button></div>
    <ol>{steps.map(([icon, title, text]) => <li key={title}><Icon name={icon} size={24}/><b>{title}</b><span>{text}</span></li>)}</ol>
  </section>;
}

// period --------------------------------------------------------------------

function StepRanking({rows, many, openPage}) {
  if (!rows.length) return <p className="empty">所选时段没有不合格或待定的步骤。</p>;
  const max = Math.max(...rows.map(r => r.failed + r.uncertain));
  const pick = r => openPage('cycles', r.failed ? {station: r.station, check: r.check, results: 'ng'} : {station: r.station, results: 'review'});
  return <ol className="ov-rank">{rows.slice(0, 6).map(r => <li key={`${r.station}/${r.key}`}><button onClick={() => pick(r)}
    title={`${r.stationName} ${r.name}：${r.cycles} 轮中不合格 ${r.failed}，看不清或待定 ${r.uncertain}。点击查看${r.failed ? '不合格' : '待复核'}的轮`}>
    <span className="ov-rank-name"><b>{r.name}</b>{many && <span>{r.stationName}</span>}</span>
    <span className="ov-rank-value"><b>{r.failed}</b> / {r.cycles} 轮<em>{pct(r.failRate)}</em></span>
    <span className="ov-rank-track">{r.failed > 0 && <i className="ov-fill-ng" style={{width: `${r.failed / max * 100}%`}}/>}
      {r.uncertain > 0 && <i className="ov-fill-review" style={{width: `${r.uncertain / max * 100}%`}}/>}</span>
  </button></li>)}</ol>;
}

function StationTable({rows, buckets, views, openPage}) {
  const viewOf = Object.fromEntries(views.map(v => [v.id, v]));
  return <div className="ov-scroll"><table className="table ov-compare"><thead><tr><th>工位</th><th>状态</th><th>合规率</th><th>产量</th>
    <th className="num">用时中位</th><th>合规率趋势</th></tr></thead>
    <tbody>{rows.map(({station: s, totals: t, cycleDuration, trend}) => <tr key={s.id}>
      <td><button className="link ov-name" title={`查看「${s.name}」的合规报表`} onClick={() => openPage('quality', {station: s.id})}>{s.name}</button></td>
      <td>{viewOf[s.id] && <State view={viewOf[s.id]}/>}</td>
      <td><b className="ov-cell-num">{pct(t.compliance)}</b><span className="ov-cell-sub">{t.ok + t.ng ? `${t.ok} / ${t.ok + t.ng}` : '暂无数据'}</span></td>
      <td><b className="ov-cell-num">{t.cycles}</b>{t.cycles > 0 && <SplitBar totals={t}/>}</td>
      <td className="num">{mmss(cycleDuration.median)}</td>
      <td><RateSpark rows={alignTrend(buckets, trend)}/></td></tr>)}</tbody></table></div>;
}

function RecentCycles({rows, many, openPage}) {
  return <div className="ov-scroll"><table className="table ov-cycles"><thead><tr><th>开始</th>{many && <th>工位</th>}<th className="num">用时</th>
    <th>结论</th><th>问题步骤</th></tr></thead>
    <tbody>{rows.map(c => {
      const open = () => openPage('cycles', {station: c.station, cycle: c.id});
      return <tr key={c.id} onClick={open}><td><button className="link" onClick={e => { e.stopPropagation(); open(); }}
        aria-label={`查看 ${clock(c.startedAt)} 这一轮`}>{clock(c.startedAt)}</button></td>
        {many && <td className="ov-ellipsis" title={c.stationName}>{c.stationName}</td>}<td className="num">{mmss(c.durationS)}</td>
        <td><ResultChip result={c.effective}/></td>
        <td className="ov-ellipsis ov-problems" title={c.problems.join('、')}>{c.problems.join('、') || '—'}</td></tr>;
    })}</tbody></table></div>;
}

function Period({data, stations, views, filters, stale, openPage}) {
  const {rows: buckets, note} = windowTrend(data.trend, data.bucket), many = data.stations.length > 1;
  const unit = data.bucket === 'hour' ? '按小时' : '按天', only = data.stations[0];
  const issues = data.issueTypes.map(i => ({name: ISSUE_NAMES[i.type] || i.type, count: i.count}));
  const ends = Object.entries(data.endReasons).map(([k, count]) => ({name: END_NAMES[k] || '其他', count})).sort((a, b) => b.count - a.count);
  const caption = [unit, note].filter(Boolean).join(' · ');
  return <div className={`ov-period${stale ? ' is-stale' : ''}`}>
    <Panel title="合规率趋势" className="ov-a" extra={<span className="ov-note"><i className="ov-ref-key"/>整个时段 {pct(data.totals.compliance)}</span>}>
      <p className="ov-caption">{caption} · 每个点为合格轮数 ÷ 已判定轮数</p>
      <RateArea rows={buckets} total={data.totals.compliance} height={CHART_H}/></Panel>
    <Panel title="产量" className="ov-b" extra={<ResultLegend/>}><p className="ov-caption">{caption}</p>
      <OutputBars rows={buckets} height={CHART_H}/></Panel>
    <Panel title="不合格步骤排行" className="ov-c" extra={<span className="ov-note"><i className="ov-swatch ov-fill-ng"/>不合格
      <i className="ov-swatch ov-fill-review"/>待定</span>}><StepRanking rows={data.stepRanking} many={many} openPage={openPage}/></Panel>
    {many ? <Panel title="工位对比" className="ov-a"><StationTable rows={data.stations} buckets={buckets} views={views} openPage={openPage}/></Panel> :
      <Panel title="每轮用时" className="ov-a" extra={<ResultLegend/>}>
        <p className="ov-caption">最近 {only.recent.length} 轮，点一根柱子查看那一轮</p>
        <DurationBars rows={only.recent} median={only.cycleDuration.median} height={CHART_H}
          onPick={c => openPage('cycles', {station: only.station.id, cycle: c.id})}/>
        <dl className="ov-spread"><div><dt><i className="ov-ref-key"/>中位</dt><dd>{mmss(only.cycleDuration.median)}</dd></div>
          <div><dt>多数轮（10%–90%）</dt><dd>{mmss(only.cycleDuration.p10)} – {mmss(only.cycleDuration.p90)}</dd></div>
          <div><dt>最短</dt><dd>{mmss(only.cycleDuration.min)}</dd></div><div><dt>最长</dt><dd>{mmss(only.cycleDuration.max)}</dd></div></dl></Panel>}
    <Panel title="最近的轮" className="ov-b" extra={!many && <button className="link" onClick={() => openPage('cycles', {station: only.station.id})}>全部</button>}>
      <RecentCycles rows={data.recent.slice(0, Math.max(7, Math.min(12, stations.length + 4)))} many={many} openPage={openPage}/></Panel>
    <Panel title="问题类型" className="ov-c ov-issues">
      {issues.length ? <CountBars rows={issues} unit="处"/> : <p className="empty">所选时段没有判出问题。</p>}
      <h3 className="ov-sub">每轮怎样结束</h3><CountBars rows={ends} unit="轮"/></Panel>
  </div>;
}

// The chosen period is empty: point at the latest cycle there is, one click away.
function EmptyPeriod({filters, setFilters}) {
  const [data] = usePoll(() => api(`/api/board/overview${query({sources: 'live,replay', recent: 1})}`), [], 60000);
  const last = data?.recent[0], started = last && new Date(last.startedAt);
  const range = last && ['today', 'd7', 'd30'].find(r => started >= new Date(rangeBounds(r).start)) || 'all';
  const same = range === filters.range && last?.source === filters.sources[0];
  return <section className="panel ov-empty"><Icon name="chart" size={34}/>
    <div><h2>{RANGES[filters.range]}还没有{SOURCE_NAMES[filters.sources[0]]}的轮记录</h2>
      <p>{!data ? '正在查找最近的记录…' : !last ? '工位完成第一轮后，这里会显示合规率趋势、产量和不合格步骤。' :
        `最近一轮是 ${clock(last.startedAt)}，${last.stationName}，来自${SOURCE_NAMES[last.source]}。`}</p></div>
    {last && !same && setFilters && <button className="primary" onClick={() => setFilters({...filters, range, sources: [last.source]})}>
      查看{RANGES[range]}的{SOURCE_NAMES[last.source]}</button>}
  </section>;
}

export function Overview({stations, filters, setFilters, videoMode = null, openStation, openSetup, openPage}) {
  const params = {sources: filters.sources.join(','), ...rangeBounds(filters.range), bucket: filters.range === 'today' ? 'hour' : 'day',
    recent: stations.length === 1 ? 30 : 12};
  const key = JSON.stringify(params);
  const [fresh, error, , polledAt] = usePoll(() => api(`/api/board/overview${query(params)}`), [key], OVERVIEW_POLL_MS);
  // 切换时段时先保留上一份数据（变淡），避免整页闪空；请求失败就不再显示，免得和所选时段对不上。
  const held = useRef(null);
  if (fresh) held.current = fresh;
  const data = fresh || (error ? null : held.current);
  const live = useStationsNow(stations);
  const openedAt = useRef(Date.now()).current;
  const now = Math.max(useNow(), polledAt || 0, live.polledAt || 0);
  if (!stations.length) return <div className="page"><FirstStation openSetup={openSetup}/></div>;
  const stale = !fresh && Boolean(data) || linkOf({status: fresh, polledAt, error, now, every: OVERVIEW_POLL_MS}) === 'offline';
  const list = stations.map(s => live.list?.find(l => l.id === s.id) || s);
  const views = list.map(s => ({id: s.id, ...cardView({station: s, live: s.live, stream: live.streams[s.id],
    polledAt: live.polledAt || openedAt, error: live.error, now, every: live.every})}));
  const names = Object.fromEntries(list.map(s => [s.id, s.name]));
  const failed = error || live.error;
  return <div className="page ov-page">
    {live.feeds}
    {failed && <Notice tone="danger">连不上看板服务，正在重试（{failed}）{data && polledAt ? `。以下数据停在 ${timeOf(polledAt, now)}` : ''}</Notice>}
    <Headline data={data} filters={filters} stale={stale} views={views} names={names} openStation={openStation} openPage={openPage}/>
    <Reminders items={live.reminders} names={names} recent={data?.recent || []} openPage={openPage}/>
    <Stations list={list} views={views} rows={data?.stations || []} latest={data?.recent || []} videoMode={videoMode} stale={stale} now={now}
      openStation={openStation} openSetup={openSetup} openPage={openPage}/>
    {!data ? !error && <p className="empty">加载中…</p> : data.totals.cycles ?
      <Period data={data} stations={list} views={views} filters={filters} stale={stale} openPage={openPage}/> :
      <EmptyPeriod filters={filters} setFilters={setFilters}/>}
  </div>;
}
