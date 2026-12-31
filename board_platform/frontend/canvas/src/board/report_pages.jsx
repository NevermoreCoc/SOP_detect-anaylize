// Compliance report, cycle-time analysis and traceability: all from cycle records merged with reviews.
import React, {useEffect, useRef, useState} from 'react';
import {api, clock, END_NAMES, FIELD_NAMES, ISSUE_NAMES, keyframeUrl, mmss, pct, progressText, query,
  rangeBounds, RESULT_NAMES, replayUrl, secs, SOURCE_NAMES, stepKey} from './api.js';
import {CountBars, CycleScatter, CycleTimeline, DurationChart, RankBars, SpreadRows, StepStrip, TrendChart} from './charts.jsx';
import {Kpi, Notice, Panel, ResultChip, usePoll} from './common.jsx';
import {Icon} from './icons.jsx';
import {fieldOf, looseIssues, outcomeCounts, outOfPlace, pathGroups, spread, stepReasons} from './report_model.js';

const PAGE_SIZE = 50;

// While a changed filter loads, keep the previous answer of the same station on screen (dimmed) instead of blanking the page.
function useHeldPoll(stationId, path, params) {
  const [data, error, reload] = usePoll(() => api(`${path}${query(params)}`), [path, JSON.stringify(params)], 20000);
  const held = useRef({});
  if (data) held.current = {stationId, data};
  const old = held.current.stationId === stationId && !error ? held.current.data : null;
  return {data: data || old, error, reload, stale: !data && !!old};
}

function useSummary(station, filters, bucket) {
  return useHeldPoll(station.id, `/api/board/stations/${station.id}/summary`,
    {sources: filters.sources.join(','), bucket, ...rangeBounds(filters.range)});
}

function Blank({icon = 'chart', title, children}) {
  return <div className="rp-blank"><span><Icon name={icon} size={30}/></span><b>{title}</b>{children}</div>;
}

function EmptyHint({filters, setFilters}) {
  const other = filters.sources[0] === 'replay' ? 'live' : 'replay';
  return <Blank title={`这个时间范围内没有${SOURCE_NAMES[filters.sources[0]]}的轮记录`}>
    <div className="rp-actions">{filters.range !== 'all' && <button onClick={() => setFilters({...filters, range: 'all'})}>看全部时间</button>}
      <button onClick={() => setFilters({...filters, sources: [other], range: 'all'})}>改看{SOURCE_NAMES[other]}</button></div></Blank>;
}

const Failure = ({error, retry}) => <Notice tone="danger">数据没有读出来：{error} <button className="link" onClick={retry}>重试</button></Notice>;
const Loading = () => <p className="empty">加载中…</p>;
const troubled = cycle => cycle.steps.filter(s => s.outcome === 'failed');

// The page's headline number on the theme gradient, with an optional 0–1 meter.
function Hero({label, value, sub, meter, note}) {
  return <section className="rp-hero"><div className="rp-hero-label">{label}</div><div className="rp-hero-value">{value}</div>
    {meter !== null && meter !== undefined && <div className="rp-meter" aria-hidden="true"><i style={{width: `${meter * 100}%`}}/></div>}
    <div className="rp-hero-sub">{sub}</div>{note && <div className="rp-hero-note">{note}</div>}</section>;
}

const BUCKET_NAMES = {hour: '按小时', day: '按天', shift: '按班次'};

export function Quality({station, filters, setFilters, goCycles}) {
  const usual = filters.range === 'today' ? 'hour' : 'day';
  const [bucket, setBucket] = useState(usual);
  useEffect(() => setBucket(usual), [usual]);
  const {data, error, reload, stale} = useSummary(station, filters, bucket);
  const {data: recent} = useHeldPoll(station.id, `/api/board/stations/${station.id}/cycles`,
    {sources: filters.sources.join(','), results: 'ng', limit: 24, ...rangeBounds(filters.range)});
  if (error && !data) return <Failure error={error} retry={reload}/>;
  if (!data) return <Loading/>;
  const t = data.totals, judged = t.ok + t.ng, worst = data.stepRanking.find(s => s.failed);
  if (!t.cycles) return <EmptyHint filters={filters} setFilters={setFilters}/>;
  return <div className={`page rp-page${stale ? ' rp-stale' : ''}`} aria-busy={stale}>
    <div className="rp-top">
      <Hero label="合规率（按轮）" value={pct(t.compliance)} meter={t.compliance} sub={`合格 ${t.ok} 轮 / 已判定 ${judged} 轮`}
        note={`已判定 ${judged} / 共 ${t.cycles} 轮${t.pending ? `，${t.pending} 轮待复核，不计入` : ''}`}/>
      <div className="kpis">
        <Kpi icon="alert" label="不合格" value={<>{t.ng}<small> 轮</small></>} tone={t.ng ? 'bad' : null} sub={judged ? `占已判定的 ${pct(t.ng / judged)}` : '还没有已判定的轮'}/>
        <Kpi icon="review" label="待复核" value={<>{t.pending}<small> 轮</small></>} tone={t.pending ? 'warn' : null} sub={`占全部 ${t.cycles} 轮的 ${pct(t.pending / t.cycles)}`}/>
        <Kpi icon="chart" label="最常出错的步骤" value={<span className="rp-kpi-text">{worst ? worst.name : t.ng ? '—' : '没有'}</span>}
          sub={worst ? `${worst.cycles} 轮里有 ${worst.failed} 轮不合格（${pct(worst.failRate)}）` : t.ng ? '不合格的轮没有记下是哪一步' : '所有步骤都没有不合格'}/>
      </div>
    </div>
    <div className="rp-split">
      <Panel title="合规率与产量" extra={<div className="seg-group" role="group" aria-label="时段">{Object.entries(BUCKET_NAMES).map(([k, v]) =>
        <button key={k} className={bucket === k ? 'on' : ''} aria-pressed={bucket === k} onClick={() => setBucket(k)}>{v}</button>)}</div>}>
        <TrendChart trend={data.trend} overall={t.compliance}/>
      </Panel>
      <div className="rp-column">
        <Panel title="不合格步骤排行">
          <RankBars rows={data.stepRanking} onPick={r => goCycles(r.failed ? {check: r.check} : {results: 'review'})}/>
        </Panel>
        <Panel title="问题类型与结束方式"><div className="rp-two">
          <div><h3>问题类型</h3>{data.issueTypes.length ? <CountBars unit="条" rows={data.issueTypes.map(i =>
            ({key: i.type, name: ISSUE_NAMES[i.type] || i.type, value: i.count}))}/> : <p className="empty">没有问题记录。</p>}
            {data.issueTypes.length > 0 && <p className="rp-note">同一轮可以有多条问题。</p>}</div>
          <div><h3>每轮怎么结束</h3><CountBars unit="轮" rows={Object.entries(data.endReasons).sort((a, b) => b[1] - a[1])
            .map(([k, v]) => ({key: k, name: END_NAMES[k] || k, value: v}))}/></div></div></Panel>
      </div>
    </div>
    <FailedCycles cycles={recent?.cycles} total={recent?.total} goCycles={goCycles}/>
  </div>;
}

// A frame file may be gone (cleaned up, or the PC is off): say so instead of showing a broken image.
function Picture({url, alt = ''}) {
  const [broken, setBroken] = useState(false);
  return broken ? <span className="rp-shot-none">画面没有加载出来</span> : <img src={url} alt={alt} loading="lazy" onError={() => setBroken(true)}/>;
}

function Shot({cycle, step, url, onOpen}) {
  return <button className="rp-shot" onClick={onOpen}>
    <Picture url={url}/>
    <span className="rp-shot-cap"><b>{step.name}</b><span>{clock(cycle.startedAt)}</span></span></button>;
}

// Failed steps with a frame become pictures; cycles without any stay a compact list.
function FailedCycles({cycles, total, goCycles}) {
  const [all, setAll] = useState(false);
  if (!cycles) return <Panel title="最近不合格的轮"><Loading/></Panel>;
  const shots = cycles.flatMap(c => troubled(c).map(s => ({cycle: c, step: s, url: keyframeUrl(c, stepKey(s))})).filter(x => x.url));
  const pictured = new Set(shots.map(s => s.cycle.id)), plain = cycles.filter(c => !pictured.has(c.id)), shown = all ? plain : plain.slice(0, 8);
  return <Panel title="最近不合格的轮" extra={total > 0 && <button className="ghost" onClick={() => goCycles({results: 'ng'})}>在追溯里看全部 {total} 轮</button>}>
    {!cycles.length && <p className="rp-good">这个范围内没有不合格的轮。</p>}
    {shots.length > 0 && <div className="rp-wall">{shots.slice(0, 18).map(s => <Shot key={`${s.cycle.id}-${stepKey(s.step)}`} {...s} onOpen={() => goCycles({cycle: s.cycle.id})}/>)}</div>}
    {plain.length > 0 && <>{shots.length > 0 && <h3>没有留下画面的轮</h3>}
      <div className="rp-plain">{shown.map(c => { const bad = troubled(c);
        return <button key={c.id} className="rp-plain-row" onClick={() => goCycles({cycle: c.id})}>
          <time>{clock(c.startedAt)}</time><StepStrip steps={c.steps}/>
          <span className="rp-plain-why">{bad.length ? bad.map(s => s.name).join('、') : c.issues[0]?.message || '没有记下是哪一步'}</span>
          <span className="muted">{secs(c.durationS)}</span><Icon name="right" size={16}/></button>; })}</div>
      {plain.length > 8 && <button className="link" aria-expanded={all} onClick={() => setAll(!all)}>{all ? '收起' : `再显示 ${plain.length - 8} 轮`}</button>}</>}
  </Panel>;
}

export function Takt({station, filters, setFilters, goCycles}) {
  const {data, error, reload, stale} = useSummary(station, filters, 'day');
  if (error && !data) return <Failure error={error} retry={reload}/>;
  if (!data) return <Loading/>;
  if (!data.totals.cycles) return <EmptyHint filters={filters} setFilters={setFilters}/>;
  const points = data.cycleDurations, of = test => spread(points.filter(p => test(p.effective)).map(p => p.durationS));
  const ok = of(r => r === 'ok'), other = of(r => r !== 'ok'), t = data.totals;
  return <div className={`page rp-page${stale ? ' rp-stale' : ''}`} aria-busy={stale}>
    <div className="rp-top">
      <Hero label="合格轮的时长（中位）" value={secs(ok.median)} sub={ok.n ? `${ok.n} 轮合格，一半不超过这个时长` : '还没有合格的轮'}
        note="从一轮开始到结束的实际用时，不是标准节拍"/>
      <div className="kpis">
        <Kpi icon="clock" label="合格轮 P90" value={secs(ok.p90)} sub="九成合格轮不超过"/>
        <Kpi icon="cycles" label="合格轮最短 – 最长" value={ok.n ? `${mmss(ok.min)} – ${mmss(ok.max)}` : '—'} sub="分:秒"/>
        <Kpi icon="alert" label="其它轮的时长（中位）" value={secs(other.median)} sub={other.n ? `不合格 ${t.ng} 轮，待复核 ${t.pending} 轮` : '没有不合格或待复核的轮'}/>
      </div>
    </div>
    <div className="rp-even">
      <Panel title="每轮时长分布"><DurationChart points={points}/></Panel>
      <Panel title="每轮时长随时间的变化"><CycleScatter points={points} onPick={p => goCycles({cycle: p.id})}/></Panel>
    </div>
    <Panel title="各步耗时分布">{data.stepDurations.some(r => r.n) ? <SpreadRows rows={data.stepDurations}/> :
      <p className="empty">还没有带完成时间的步骤。</p>}</Panel>
  </div>;
}

function Reasons({reasons}) {
  return reasons.map(r => <p key={r.text} className="rp-reason">{r.text}{r.times > 1 && <b>（{r.times} 处）</b>}</p>);
}

const sinceStart = (cycle, v) => mmss(v - cycle.window.start_s);

function StepLinks({cycle, step}) {
  const at = step.completedS ?? step.startS, url = replayUrl(cycle, at ?? cycle.window.end_s);
  return url && <a className="link" href={url} target="_blank" rel="noreferrer">{at === null ? '回看本轮结尾' : '回看这一步'} ↗</a>;
}

const Frame = ({cycle, step}) => { const url = keyframeUrl(cycle, stepKey(step));
  return url && <a className="rp-frame" href={url} target="_blank" rel="noreferrer"><Picture url={url} alt={`${step.name}的画面`}/></a>; };

// Steps in recipe order: unfinished ones open with the reason, each run of finished ones folded into one line.
function AssemblyPath({cycle}) {
  return <ol className="rp-path">{pathGroups(cycle.steps).map(g => g.done ? <li key={stepKey(g.done[0])} className="f-done">
    <span className="rp-node"><Icon name="check" size={14}/></span>
    <details><summary><b>已完成 {g.done.length} 步</b><span>{g.done.map(s => s.name).join('、')}</span></summary>
      <ul>{g.done.map(s => <li key={stepKey(s)}><b>{s.name}</b>
        <span>{s.startS !== null && `${sinceStart(cycle, s.startS)} 开始`}{s.durationS !== null && `，用时 ${secs(s.durationS)}`}{s.standardS ? `（标准 ${s.standardS} 秒）` : ''}</span>
        <StepLinks cycle={cycle} step={s}/><Frame cycle={cycle} step={s}/></li>)}</ul></details></li> :
    <OpenStep key={stepKey(g.step)} cycle={cycle} step={g.step}/>)}</ol>;
}

function OpenStep({cycle, step}) {
  const f = fieldOf(step);
  return <li className={`f-${f}`}><span className="rp-node"><Icon name={f === 'failed' ? 'cross' : 'review'} size={14}/></span>
    <div className="rp-open"><div className="rp-open-body">
      <div className="rp-open-head"><b>{step.name}</b><span className={`field-chip f-${f}`}>{FIELD_NAMES[f]}</span></div>
      <Reasons reasons={stepReasons(cycle, step)}/>
      {step.need && <p className="rp-need">要求：{step.need}</p>}
      <p className="rp-facts">{[progressText(step.progress), step.startS !== null && `${sinceStart(cycle, step.startS)} 开始`,
        step.completedS !== null && `${sinceStart(cycle, step.completedS)} 完成`].filter(Boolean).join(' · ')} <StepLinks cycle={cycle} step={step}/></p>
    </div><Frame cycle={cycle} step={step}/></div></li>;
}

// Recipe order next to what happened. The kernel's observed order counts accepted evidence only; when it is
// empty, the steps are shown by when each first appeared (candidate evidence included) and labelled so.
function OrderFacet({cycle}) {
  const byCheck = Object.fromEntries(cycle.steps.map(s => [s.check, s])), nameOf = c => byCheck[c]?.name || c;
  const expected = cycle.order?.expected?.length ? cycle.order.expected : [...new Set(cycle.steps.map(s => s.check))];
  const kernel = [...new Set(cycle.order?.observed || [])];
  const firstSeen = [...new Set(cycle.steps.filter(s => s.startS !== null).sort((a, b) => a.startS - b.startS).map(s => s.check))];
  const actual = kernel.length ? kernel : firstSeen, rank = Object.fromEntries(expected.map((c, i) => [c, i]));
  const moved = new Set(outOfPlace(actual.map(c => rank[c] ?? expected.length)).map(i => actual[i]));
  const wrong = cycle.issues.some(i => i.type === 'wrong_order');
  return <div className="rp-order">
    <h3>工艺顺序</h3><ol>{expected.map((c, i) => <li key={c}><i>{i + 1}</i>{nameOf(c)}</li>)}</ol>
    <h3>{kernel.length ? '实际顺序' : '首次出现的顺序'}</h3>
    {actual.length ? <ol>{actual.map(c => <li key={c} className={moved.has(c) ? 'moved' : ''}><i>{(rank[c] ?? -1) + 1 || '·'}</i>{nameOf(c)}{moved.has(c) && <em>位置不同</em>}</li>)}</ol> :
      <p className="empty">没有看到任何步骤。</p>}
    <p className="rp-note">{!kernel.length && '这里包含还没确认的证据，先后仅供参考。'}{moved.size > 0 && '标“位置不同”的步骤，先后和工艺清单不一样；算不算错以判定为准。'}
      {wrong ? '本轮判出了顺序错误，原因见对应步骤。' : '本轮没有判出顺序错误。'}</p>
  </div>;
}

function CycleDetail({station, cycleId}) {
  const [cycle, setCycle] = useState(null);
  const [error, setError] = useState(null);
  const load = () => { setError(null); return api(`/api/board/stations/${station.id}/cycles/${cycleId}`); };
  useEffect(() => { let live = true; setCycle(null);
    load().then(c => live && setCycle(c), e => live && setError(e.message)); return () => { live = false; }; }, [station.id, cycleId]);
  if (!cycle) return error ? <Failure error={error} retry={() => load().then(setCycle, e => setError(e.message))}/> : <Loading/>;
  const replay = replayUrl(cycle), n = outcomeCounts(cycle.steps), other = looseIssues(cycle);
  const nameOf = check => cycle.steps.find(s => s.check === check)?.name || check;
  return <div className="rp-detail">
    <header className={`rp-verdict v-${cycle.effective}`}>
      <span className="rp-verdict-icon"><Icon name={{ok: 'check', ng: 'cross', review: 'review'}[cycle.effective]} size={28}/></span>
      <div><h2>{RESULT_NAMES[cycle.effective]}</h2>
        <p>{[`完成 ${n.done}/${cycle.steps.length} 步`, n.failed && `未完成 ${n.failed} 步`, n.confirm && `需确认 ${n.confirm} 步`].filter(Boolean).join('，')}</p></div>
      <dl><div><dt>开始</dt><dd>{new Date(cycle.startedAt).getFullYear()}/{clock(cycle.startedAt)}</dd></div><div><dt>时长</dt><dd>{secs(cycle.durationS)}</dd></div>
        <div><dt>结束方式</dt><dd>{END_NAMES[cycle.endReason] || cycle.endReason}</dd></div>
        <div><dt>来源</dt><dd>{SOURCE_NAMES[cycle.source] || cycle.source}</dd></div><div><dt>工艺</dt><dd>{cycle.recipe.title || cycle.recipe.id} v{cycle.recipe.version}</dd></div></dl>
      {replay && <a className="ghost" href={replay} target="_blank" rel="noreferrer">在回放页打开 ↗</a>}
    </header>
    {cycle.developmentTrust?.length > 0 && <Notice tone="warn">这些步骤的识别还没有验收，本轮按开发信任判定：{cycle.developmentTrust.map(nameOf).join('、')}</Notice>}
    <section><h3>步骤</h3><AssemblyPath cycle={cycle}/></section>
    {other.length > 0 && <section><h3>其它问题</h3>{other.map(i => <p key={i.type + i.message} className="rp-reason"><b>{ISSUE_NAMES[i.type] || i.type}</b> {i.message}
      {i.times > 1 && <b>（{i.times} 处）</b>}</p>)}</section>}
    <section><h3>时间线</h3><CycleTimeline cycle={cycle}/></section>
    <section><OrderFacet cycle={cycle}/></section>
  </div>;
}

const RESULT_FILTERS = [['', '全部', 'cycles'], ['ng', '不合格', 'ng'], ['review', '待复核', 'pending'], ['ok', '合格', 'ok']];

export function Cycles({station, filters, setFilters, params, setParams}) {
  const page = Math.max(1, parseInt(params.page, 10) || 1), selected = params.cycle;
  const scope = {sources: filters.sources.join(','), ...rangeBounds(filters.range)};
  const {data, error, reload, stale} = useHeldPoll(station.id, `/api/board/stations/${station.id}/cycles`,
    {...scope, results: params.results || '', check: params.check || '', limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE});
  const {data: summary} = useSummary(station, filters, 'day');
  const listTop = useRef(null);
  const pick = patch => setParams({...params, page: '', ...patch});
  const turn = n => { pick({page: n > 1 ? String(n) : ''}); listTop.current?.scrollIntoView({block: 'start'}); };
  const total = data?.total || 0, pages = Math.max(1, Math.ceil(total / PAGE_SIZE)), filtered = !!(params.results || params.check);
  // A shorter list (new range, or an old link) may not reach this page any more.
  useEffect(() => { if (data && !stale && page > pages) pick({page: pages > 1 ? String(pages) : ''}); }, [data, stale, page, pages]);
  const failed = [...new Map((summary?.stepRanking || []).filter(s => s.failed).map(s => [s.check, s.name])).entries()];
  const nameOf = check => (summary?.stepRanking || []).find(s => s.check === check)?.name || station.steps?.find(s => s.check === check)?.name || check;
  if (params.check && !failed.some(([c]) => c === params.check)) failed.unshift([params.check, nameOf(params.check)]);
  const clear = () => pick({results: '', check: ''});
  const longest = Math.max(1, ...(data?.cycles || []).map(c => c.durationS));
  return <div className="page rp-page">
    <div className="rp-filters" ref={listTop}>
      <div className="seg-group" role="group" aria-label="结论">{RESULT_FILTERS.map(([k, name, field]) =>
        <button key={k} className={(params.results || '') === k ? 'on' : ''} aria-pressed={(params.results || '') === k} onClick={() => pick({results: k})}>
          {name}{summary && !params.check && <span className="rp-n">{summary.totals[field]}</span>}</button>)}</div>
      <label>不合格步骤 <select value={params.check || ''} onChange={e => pick({check: e.target.value})}>
        <option value="">不限</option>{failed.map(([check, name]) => <option key={check} value={check}>{name}</option>)}</select></label>
      {filtered && <button className="link" onClick={clear}>清除筛选</button>}
      <span className="muted" role="status">{data ? `${filtered ? '符合条件' : '共'} ${total} 轮` : ''}</span>
    </div>
    {error && <Failure error={error} retry={reload}/>}
    {!data && !error && <Loading/>}
    <div className={`rp-trace${selected ? ' with-detail' : ''}`}>
      {data && <div className={`rp-list${stale ? ' rp-stale' : ''}`} aria-busy={stale}>
        {!total ? (filtered ? <Blank icon="cycles" title="没有符合筛选条件的轮"><p>{[params.results && RESULT_NAMES[params.results], params.check && `“${nameOf(params.check)}”不合格`].filter(Boolean).join('，且')}</p>
          <div className="rp-actions"><button onClick={clear}>清除筛选</button></div></Blank> : <EmptyHint filters={filters} setFilters={setFilters}/>) :
          <><table className="table rp-table rp-cycles"><thead><tr><th>开始</th><th>结论</th><th>时长</th><th className="c-strip">步骤</th><th>没有做好的步骤</th><th className="c-end">结束方式</th></tr></thead>
            <tbody>{data.cycles.map(c => { const bad = c.steps.filter(s => s.outcome !== 'done');
              return <tr key={c.id} className={c.id === selected ? 'selected' : ''} onClick={() => setParams({...params, cycle: c.id})}>
                <td className="c-time"><button aria-current={c.id === selected ? 'true' : undefined} aria-label={`打开 ${clock(c.startedAt)} 的轮，${RESULT_NAMES[c.effective]}`}>{clock(c.startedAt)}</button></td>
                <td className="c-result"><ResultChip result={c.effective}/></td>
                <td className="c-dur"><span>{secs(c.durationS)}</span><i aria-hidden="true"><b style={{width: `${c.durationS / longest * 100}%`}}/></i></td>
                <td className="c-strip"><StepStrip steps={c.steps}/></td>
                <td className="c-bad">{bad.length ? <>{bad.slice(0, 3).map(s => s.name).join('、')}{bad.length > 3 && ` 等 ${bad.length} 步`}</> :
                  <span className="muted">{c.effective === 'ok' ? `${c.steps.length} 步全部完成` : c.issues.length ? [...new Set(c.issues.map(i => ISSUE_NAMES[i.type] || i.type))].join('、') : '—'}</span>}</td>
                <td className="c-end">{END_NAMES[c.endReason] || c.endReason}</td></tr>; })}</tbody></table>
          {pages > 1 && <nav className="rp-pages" aria-label="翻页"><button disabled={page <= 1} onClick={() => turn(page - 1)}>上一页</button>
            <span>第 {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, total)} 轮，共 {total} 轮（{page}/{pages} 页）</span>
            <button disabled={page >= pages} onClick={() => turn(page + 1)}>下一页</button></nav>}</>}
      </div>}
      {selected && <aside className="rp-side" aria-label="这一轮的详情"><div className="rp-side-bar"><span>这一轮的详情</span>
        <button onClick={() => setParams({...params, cycle: ''})}><Icon name="cross" size={16}/>关闭</button></div>
        <div className="rp-side-scroll" tabIndex={0} role="region" aria-label="详情内容"><CycleDetail station={station} cycleId={selected}/></div></aside>}
    </div>
  </div>;
}
