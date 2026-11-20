// C 合规与质量报表, D 节拍与工时分析, E 单件追溯 — all from cycle records merged with reviews.
import React, {useEffect, useState} from 'react';
import {api, clock, END_NAMES, FIELD_NAMES, ISSUE_NAMES, keyframeUrl, mmss, OUTCOME_FIELD, pct, progressText, query,
  rangeBounds, replayUrl, secs, SOURCE_NAMES, stepKey} from './api.js';
import {Bars, CycleScatter, RankBars, RateLine, SpreadRows} from './charts.jsx';
import {Kpi, Notice, Panel, ResultChip, usePoll} from './common.jsx';

function useSummary(station, filters, bucket) {
  const params = {sources: filters.sources.join(','), bucket, ...rangeBounds(filters.range)};
  return usePoll(() => api(`/api/board/stations/${station.id}/summary${query(params)}`),
    [station.id, JSON.stringify(params)], 20000);
}

function EmptyHint({filters, setFilters}) {
  if (filters.sources.includes('synthetic')) return <Notice>所选范围内没有轮记录。</Notice>;
  return <Notice>所选数据源（{filters.sources.map(s => SOURCE_NAMES[s]).join('、')}）在这个时间范围内还没有轮记录。
    <button className="link" onClick={() => setFilters({...filters, sources: [...filters.sources, 'replay', 'synthetic']
      .filter((v, i, a) => a.indexOf(v) === i), range: 'all'})}>改看全部时间的回放和合成演示数据</button></Notice>;
}

function failedSteps(cycle) { return cycle.steps.filter(s => s.outcome === 'failed'); }

export function Quality({station, filters, setFilters, goCycles}) {
  const [bucket, setBucket] = useState(filters.range === 'today' ? 'hour' : 'day');
  useEffect(() => setBucket(filters.range === 'today' ? 'hour' : 'day'), [filters.range]);
  const [data, error] = useSummary(station, filters, bucket);
  const params = {sources: filters.sources.join(','), results: 'ng', limit: 24, ...rangeBounds(filters.range)};
  const [wall] = usePoll(() => api(`/api/board/stations/${station.id}/cycles${query(params)}`),
    [station.id, JSON.stringify(params)], 20000);
  if (error) return <Notice tone="danger">{error}</Notice>;
  if (!data) return <p className="empty">加载中…</p>;
  const t = data.totals;
  if (!t.cycles) return <EmptyHint filters={filters} setFilters={setFilters}/>;
  return <div className="page">
    <div className="kpis">
      <Kpi label="合规率（按轮）" value={pct(t.compliance)} sub={`合格 ${t.ok} / (合格 ${t.ok} + 不合格 ${t.ng})`}/>
      <Kpi label="轮数" value={t.cycles}/>
      <Kpi label="不合格" value={t.ng} tone={t.ng ? 'bad' : null}/>
      <Kpi label="待复核" value={t.pending} tone={t.pending ? 'warn' : null} sub={`已复核 ${t.reviewed} 轮`}/>
    </div>
    <div className="grid-2">
      <Panel title="合规率趋势" extra={<select value={bucket} onChange={e => setBucket(e.target.value)}>
        <option value="hour">按小时</option><option value="day">按天</option><option value="shift">按班次</option></select>}>
        <RateLine data={data.trend} value={d => d.compliance}
          label={d => [d.bucket, `合规率 ${pct(d.compliance)}`, `合格 ${d.ok} · 不合格 ${d.ng} · 待复核 ${d.pending}`]}/>
      </Panel>
      <Panel title="轮数">
        <Bars data={data.trend} value={d => d.cycles} label={d => d.bucket} format={v => `${Math.round(v)} 轮`}/>
      </Panel>
    </div>
    <div className="grid-2">
      <Panel title="不合格步骤排行" extra={<span className="muted">点一行看对应的轮</span>}>
        <RankBars rows={data.stepRanking} onPick={r => goCycles({check: r.check, results: ''})}/>
      </Panel>
      <Panel title="问题类型">
        {data.issueTypes.length ? <table className="table"><tbody>{data.issueTypes.map(i => <tr key={i.type}>
          <td>{ISSUE_NAMES[i.type] || i.type}</td><td className="num">{i.count}</td></tr>)}</tbody></table> :
          <p className="empty">没有问题记录。</p>}
        <p className="muted small">结束方式：{Object.entries(data.endReasons).map(([k, v]) => `${END_NAMES[k] || k} ${v}`)
          .join(' · ')}</p>
      </Panel>
    </div>
    <Panel title="不合格快照" extra={<span className="muted">最近 {wall?.cycles?.length || 0} 轮不合格（以复核为准）</span>}>
      <div className="wall">{(wall?.cycles || []).flatMap(c => {
        const failed = failedSteps(c);
        return (failed.length ? failed : [null]).slice(0, 3).map(s => {
          const url = s && keyframeUrl(c, stepKey(s));
          return <button key={`${c.id}-${s ? stepKey(s) : 'x'}`} className="shot" onClick={() => goCycles({cycle: c.id})}>
            {url ? <img src={url} alt="" loading="lazy"/> : <div className="shot-none">{s?.status === 'missing' ?
              '缺失的步骤没有画面' : '无关键帧'}</div>}
            <div className="shot-cap"><b>{s ? s.name : (c.issues[0]?.message || '不合格')}</b>
              <span className="muted">{clock(c.startedAt)}</span></div></button>;
        });
      })}</div>
      {!wall?.cycles?.length && <p className="empty">没有不合格的轮。</p>}
    </Panel>
  </div>;
}

export function Takt({station, filters, setFilters, goCycles}) {
  const [data, error] = useSummary(station, filters, 'day');
  if (error) return <Notice tone="danger">{error}</Notice>;
  if (!data) return <p className="empty">加载中…</p>;
  if (!data.totals.cycles) return <EmptyHint filters={filters} setFilters={setFilters}/>;
  const d = data.cycleDuration;
  const standards = data.stepDurations.filter(s => s.standardS).length;
  return <div className="page">
    <div className="kpis">
      <Kpi label="中位节拍" value={secs(d.median)} sub={`${d.n} 轮`}/>
      <Kpi label="P90 节拍" value={secs(d.p90)} sub="90% 的轮不超过"/>
      <Kpi label="最短 / 最长" value={`${mmss(d.min)} / ${mmss(d.max)}`} sub="分:秒"/>
      <Kpi label="已设标准耗时的步骤" value={`${standards}/${data.stepDurations.length}`}
        tone={standards ? null : 'warn'} sub={standards ? '' : '在工序编排的检查项里填“标准耗时”后显示标准线'}/>
    </div>
    <Panel title="各步耗时分布" extra={<span className="muted">细线：最短–最长 · 色块：P10–P90 · 竖线：中位 · 红线：标准</span>}>
      <SpreadRows rows={data.stepDurations}/>
      <p className="muted small">步骤耗时 = 该步第一条观察开始到首次显示完成；看不清或未完成的步骤不计入。</p>
    </Panel>
    <Panel title="每轮耗时" extra={<span className="muted">点一个点打开该轮</span>}>
      <CycleScatter points={data.cycleDurations} onPick={p => goCycles({cycle: p.id})}/>
    </Panel>
  </div>;
}

// The cycle as a path of steps (after KVISIOAI's "装配路径记录"): progress, conclusion, why, when, the frame,
// and a way back to that moment in the replay.
function AssemblyPath({cycle, t0}) {
  const end = cycle.window.end_s;
  return <ol className="path">{cycle.steps.map((s, i) => {
    const field = OUTCOME_FIELD[s.outcome] || 'todo';
    const url = keyframeUrl(cycle, stepKey(s));
    const at = s.completedS ?? s.startS;
    const back = replayUrl(cycle, at ?? undefined);
    return <li key={stepKey(s)} className={`path-step f-${field}`}>
      <span className="path-dot" aria-hidden="true"/>
      <div className="path-body">
        <div className="path-meta">{progressText(s.progress) || `第 ${i + 1} 步`} · <b>{FIELD_NAMES[field]}</b>
          {s.startS !== null && <span className="muted"> · +{(s.startS - t0).toFixed(1)}s 开始</span>}
          {s.completedS !== null && <span className="muted"> · +{(s.completedS - t0).toFixed(1)}s 完成</span>}
          {s.durationS !== null && <span className="muted"> · 用时 {s.durationS.toFixed(1)}s{s.standardS ? `（标准 ${s.standardS}s）` : ''}</span>}
        </div>
        <div className="path-name">{s.name}</div>
        {s.reason && <p className={field === 'failed' ? 'reason-card' : 'reason'}>{s.reason}</p>}
        {s.need && <p className="need small">要求：{s.need}</p>}
        <div className="path-links">
          {back && at !== null && <a className="link" href={back} target="_blank" rel="noreferrer">回看这一步 ↗</a>}
          {back && at === null && <a className="link" href={replayUrl(cycle, end)} target="_blank" rel="noreferrer">回看本轮结尾 ↗</a>}
        </div>
      </div>
      {url ? <a href={url} target="_blank" rel="noreferrer"><img className="path-shot" src={url} alt="" loading="lazy"/></a> :
        <div className="path-shot none">{s.status === 'missing' ? '没有这一步的画面' : '无关键帧'}</div>}
    </li>;
  })}</ol>;
}

// Recipe order next to what happened. The kernel's observed order counts accepted evidence only; when it is
// empty, the steps are shown by when each first appeared (candidate evidence included) and labelled so.
function OrderFacet({cycle}) {
  const byCheck = Object.fromEntries(cycle.steps.map(s => [s.check, s]));
  const nameOf = c => byCheck[c]?.name || c;
  const expected = cycle.order?.expected?.length ? cycle.order.expected : [...new Set(cycle.steps.map(s => s.check))];
  const kernel = (cycle.order?.observed || []).filter((c, i, a) => a.indexOf(c) === i);
  const firstSeen = Object.values(cycle.steps.filter(s => s.startS !== null).reduce((m, s) =>
    (m[s.check] && m[s.check].startS <= s.startS ? m : {...m, [s.check]: s}), {})).sort((a, b) => a.startS - b.startS)
    .map(s => s.check);
  const actual = kernel.length ? kernel : firstSeen;
  const rank = Object.fromEntries(expected.map((c, i) => [c, i]));
  const outOfOrder = new Set(actual.filter((c, i) => actual.slice(0, i).some(p => rank[p] > rank[c])));
  const orderIssues = cycle.issues.filter(i => i.type === 'wrong_order');
  return <div className="order">
    <div className="order-row"><span className="muted">工艺顺序</span>
      <div className="chips">{expected.map((c, i) => <span key={c} className="order-chip">{i + 1}. {nameOf(c)}</span>)}</div></div>
    <div className="order-row"><span className="muted">{kernel.length ? '实际顺序' : '首次出现（含候选证据）'}</span>
      <div className="chips">{actual.length ? actual.map(c => <span key={c} className={`order-chip${outOfOrder.has(c) ? ' late' : ''}`}
        title={outOfOrder.has(c) ? '比工艺里排在它后面的步骤出现得晚' : ''}>{(rank[c] ?? -1) + 1}. {nameOf(c)}</span>) :
        <span className="muted">没有观察到任何步骤</span>}</div></div>
    {orderIssues.length ? <ul className="alerts">{orderIssues.map((i, n) => <li key={n}><b>顺序错误</b> {i.message}</li>)}</ul> :
      <p className="muted small">{kernel.length ? '内核没有判出顺序错误。' : '内核只按已确认的证据判顺序；候选证据的先后仅供参考。'}
        {outOfOrder.size ? ' 标红的步骤出现得比工艺顺序晚。' : ''}</p>}
  </div>;
}

function CycleDetail({station, cycleId, onChanged}) {
  const [cycle, setCycle] = useState(null);
  const [error, setError] = useState(null);
  const [form, setForm] = useState({verdict: 'ok', by: '', note: ''});
  const load = () => api(`/api/board/stations/${station.id}/cycles/${cycleId}`).then(setCycle, e => setError(e.message));
  useEffect(() => { setCycle(null); setError(null); load(); }, [cycleId]);
  const submit = async e => {
    e.preventDefault(); setError(null);
    if (!form.by.trim()) { setError('请填写复核人'); return; }
    try {
      setCycle(await api(`/api/board/stations/${station.id}/cycles/${cycleId}/reviews`, {method: 'POST', body: form}));
      setForm({...form, note: ''}); onChanged();
    } catch (err) { setError(err.message); }
  };
  const revoke = async n => {
    const by = form.by.trim();
    if (!by) { setError('先在复核人里填上你的名字再撤销'); return; }
    try { setCycle(await api(`/api/board/stations/${station.id}/reviews/${n}/revoke`, {method: 'POST', body: {by}}));
      onChanged(); } catch (err) { setError(err.message); }
  };
  if (!cycle) return error ? <Notice tone="danger">{error}</Notice> : <p className="empty">加载中…</p>;
  const replay = replayUrl(cycle), t0 = cycle.window.start_s;
  const revoked = new Set(cycle.reviewHistory.filter(r => r.type === 'revoke').map(r => r.revokes));
  // The kernel lists unseen steps as missing too; the path already shows them as 需确认, so only definite ones here.
  const unseen = new Set(cycle.steps.filter(s => s.outcome === 'uncertain').map(s => s.check));
  const shownIssues = cycle.issues.filter(i => !(i.type === 'missing_step' && unseen.has(i.label)));
  return <div className="detail">
    <div className="detail-head"><ResultChip result={cycle.effective} reviewed={!!cycle.review}/>
      <b>{new Date(cycle.startedAt).toLocaleString()}</b><span className="muted">{secs(cycle.durationS)} ·
        {END_NAMES[cycle.endReason] || cycle.endReason} · {SOURCE_NAMES[cycle.source]} · {cycle.recipe.id} v{cycle.recipe.version}</span>
      {cycle.source === 'synthetic' && <span className="chip chip-demo">合成演示 · {cycle.synthetic?.case}</span>}
      {replay && <a className="link" href={replay} target="_blank" rel="noreferrer">在回放页打开 ↗</a>}</div>
    {cycle.review && <Notice>内核判定 <ResultChip result={cycle.result}/>，{cycle.review.by} 复核为 <ResultChip
      result={cycle.review.verdict}/>{cycle.review.note ? `：${cycle.review.note}` : ''}</Notice>}
    {cycle.developmentTrust?.length > 0 && <Notice tone="warn">本轮按开发信任判定的检查项：{cycle.developmentTrust.join('、')}</Notice>}
    <Panel title="装配路径" extra={<span className="muted">{cycle.steps.filter(s => s.outcome === 'done').length}/{cycle.steps.length} 步完成</span>}>
      <AssemblyPath cycle={cycle} t0={t0}/>
    </Panel>
    <Panel title="顺序关系"><OrderFacet cycle={cycle}/></Panel>
    {shownIssues.length > 0 && <Panel title="内核给出的问题"><ul className="alerts">{shownIssues.map((i, n) => <li key={n}>
      <b>{ISSUE_NAMES[i.type] || i.type}</b> {i.message}</li>)}</ul></Panel>}
    <Panel title="人工复核">
      <form className="review-form" onSubmit={submit}>
        <label><input type="radio" checked={form.verdict === 'ok'} onChange={() => setForm({...form, verdict: 'ok'})}/>合格（误报）</label>
        <label><input type="radio" checked={form.verdict === 'ng'} onChange={() => setForm({...form, verdict: 'ng'})}/>不合格（属实）</label>
        <input placeholder="复核人" value={form.by} onChange={e => setForm({...form, by: e.target.value})}/>
        <input placeholder="说明（如：遮挡导致误报）" value={form.note} onChange={e => setForm({...form, note: e.target.value})}/>
        <button className="primary">提交复核</button>
      </form>
      {error && <p className="error">{error}</p>}
      {cycle.reviewHistory.length > 0 && <ul className="history">{cycle.reviewHistory.map(r => <li key={r.n}
        className={revoked.has(r.n) ? 'revoked' : ''}>{r.type === 'review' ? <>
          <ResultChip result={r.verdict}/> {r.by} · {new Date(r.at).toLocaleString()} {r.note}
          {!revoked.has(r.n) && <button className="link" onClick={() => revoke(r.n)}>撤销</button>}</> :
        <span className="muted">{r.by} 撤销了第 {r.revokes} 条 · {new Date(r.at).toLocaleString()}</span>}</li>)}</ul>}
    </Panel>
  </div>;
}

export function Cycles({station, filters, setFilters, params, setParams}) {
  const q = {sources: filters.sources.join(','), results: params.results || '', check: params.check || '',
    limit: 200, ...rangeBounds(filters.range)};
  const [data, error, reload] = usePoll(() => api(`/api/board/stations/${station.id}/cycles${query(q)}`),
    [station.id, JSON.stringify(q)], 20000);
  const [summary] = useSummary(station, filters, 'day');
  const steps = summary?.stepRanking || [];
  const selected = params.cycle;
  return <div className="page cycles-page">
    <div className="filters">
      <label>结论 <select value={params.results || ''} onChange={e => setParams({...params, results: e.target.value})}>
        <option value="">全部</option><option value="ng">不合格</option><option value="review">待复核</option>
        <option value="ok">合格</option></select></label>
      <label>不合格步骤 <select value={params.check || ''} onChange={e => setParams({...params, check: e.target.value})}>
        <option value="">不限</option>{[...new Map(steps.map(s => [s.check, s.name])).entries()].map(([check, name]) =>
          <option key={check} value={check}>{name}</option>)}
      </select></label>
      <span className="muted">{data ? `${data.total} 轮` : ''}</span>
    </div>
    {error && <Notice tone="danger">{error}</Notice>}
    {data && !data.total && <EmptyHint filters={filters} setFilters={setFilters}/>}
    <div className={`cycles-layout${selected ? ' with-detail' : ''}`}>
      <div className="cycles-list"><table className="table"><thead><tr><th>开始</th><th>耗时</th><th>结论</th>
        <th>结束方式</th><th>不合格步骤</th></tr></thead>
        <tbody>{(data?.cycles || []).map(c => <tr key={c.id} className={c.id === selected ? 'selected' : ''}
          onClick={() => setParams({...params, cycle: c.id})}>
          <td>{clock(c.startedAt)}{c.source !== 'live' && <span className={`chip chip-${c.source === 'synthetic' ? 'demo' :
            'replay'}`}>{SOURCE_NAMES[c.source]}</span>}</td>
          <td className="num">{secs(c.durationS)}</td><td><ResultChip result={c.effective} reviewed={!!c.review}/></td>
          <td>{END_NAMES[c.endReason] || c.endReason}</td>
          <td className="small">{failedSteps(c).map(s => s.name).join('、') || '—'}</td></tr>)}</tbody></table></div>
      {selected && <div className="cycles-detail"><button className="close" aria-label="关闭"
        onClick={() => setParams({...params, cycle: ''})}>×</button>
        <CycleDetail station={station} cycleId={selected} onChanged={reload}/></div>}
    </div>
  </div>;
}
