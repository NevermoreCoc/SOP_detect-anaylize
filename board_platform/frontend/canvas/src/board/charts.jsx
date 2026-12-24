// Charts of the report pages: hand-written SVG/CSS, one axis each, hover and keyboard read-outs, values also in a table.
// Result colours are the status palette and always come with a name or a shape (never colour alone).
import React, {useId, useLayoutEffect, useRef, useState} from 'react';
import {clock, FIELD_NAMES, mmss, pct, RESULT_NAMES, secs, stepKey} from './api.js';
import {bucketLabel, durationHistogram, fieldOf, quantile, rateRuns, robustRange, spreadLimit, ticksTo, timeTicks, trimTrend} from './report_model.js';

export const RESULT_COLORS = {ok: 'var(--good)', review: 'var(--warning)', ng: 'var(--critical)'};
const FIELD_COLORS = {done: 'var(--good)', failed: 'var(--critical)', confirm: 'var(--warning)', todo: 'var(--axis)', active: 'var(--accent)'};
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function useWidth() {
  const ref = useRef(null);
  const [width, setWidth] = useState(300);
  // Measured before the first paint: a chart drawn too wide would stretch the page on a phone.
  useLayoutEffect(() => {
    if (!ref.current) return undefined;
    const fit = value => setWidth(Math.max(200, Math.floor(value)));
    fit(ref.current.getBoundingClientRect().width);
    const observer = new ResizeObserver(([entry]) => fit(entry.contentRect.width));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

// One chart is one tab stop: arrow keys walk its items, Enter opens the current one.
function useCursor(count, onPick) {
  const [at, setAt] = useState(null);
  const [keyed, setKeyed] = useState(false);
  const index = at !== null && at < count ? at : null;
  const point = i => { setKeyed(false); setAt(i); };
  const onKeyDown = e => {
    if (!count) return;
    const move = {ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1}[e.key];
    const next = move ? clamp((index ?? (move > 0 ? -1 : count)) + move, 0, count - 1) : {Home: 0, End: count - 1}[e.key];
    if (next !== undefined) { e.preventDefault(); setKeyed(true); setAt(next); }
    else if (e.key === 'Escape') setAt(null);
    else if ((e.key === 'Enter' || e.key === ' ') && index !== null && onPick) { e.preventDefault(); onPick(index); }
  };
  return {index, keyed, point, props: {tabIndex: 0, role: 'group', onKeyDown, onBlur: () => setAt(null),
    onFocus: e => { if (e.target === e.currentTarget && e.currentTarget.matches(':focus-visible') && index === null && count) {
      setKeyed(true); setAt(count - 1); } }, onMouseLeave: () => setAt(null)}};
}

// tip: {head, rows: [{color, name, value}], note}. x, y in the chart's own pixels; flips before the right edge.
function Tip({tip, x, y, width, spoken}) {
  if (!tip) return null;
  const left = x > width / 2;
  return <><div className="rp-tip" aria-hidden="true" style={{left: x, top: y,
    transform: `translate(${left ? 'calc(-100% - 14px)' : '14px'}, -10px)`, maxWidth: Math.max(150, (left ? x : width - x) - 14)}}>
    <div className="rp-tip-head">{tip.head}</div>
    {tip.rows.map((r, i) => <div key={i} className="rp-tip-row">{r.color && <i style={{background: r.color}}/>}
      <b>{r.value}</b><span>{r.name}</span></div>)}
    {tip.note && <div className="rp-tip-note">{tip.note}</div>}</div>
    {spoken && <span className="rp-sr" aria-live="polite">{[tip.head, ...tip.rows.map(r => `${r.name} ${r.value}`), tip.note]
      .filter(Boolean).join('，')}</span>}</>;
}

export function DataTable({head, rows, label = '看数据表'}) {
  return <details className="rp-data"><summary>{label}</summary><div className="rp-data-scroll" tabIndex={0} role="region" aria-label={label}>
    <table className="table rp-table"><thead><tr>{head.map((h, i) => <th key={h} className={i ? 'num' : ''}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, n) => <tr key={n}>{r.map((c, i) => <td key={i} className={i ? 'num' : ''}>{c}</td>)}</tr>)}</tbody></table></div></details>;
}

const Swatch = ({color, children}) => <span className="rp-key"><i style={{background: color}}/>{children}</span>;

const topRounded = (x, y, w, h, r) => { const k = Math.min(r, w / 2, h);
  return `M${x} ${y + h}V${y + k}Q${x} ${y} ${x + k} ${y}H${x + w - k}Q${x + w} ${y} ${x + w} ${y + k}V${y + h}Z`; };

// Bottom-up stack with 2px gaps; the top part carries the rounded end. parts: [[colour, value]]
function Stack({parts, x, base, width, scale}) {
  const shown = parts.filter(p => p[1] > 0);
  let y = base;
  return shown.map(([color, value], i) => {
    const h = Math.max(1.5, value * scale - (i ? 2 : 0));
    y -= h + (i ? 2 : 0);
    return i === shown.length - 1 ? <path key={i} d={topRounded(x, y, width, h, 4)} style={{fill: color}}/> :
      <rect key={i} x={x} y={y} width={width} height={h} style={{fill: color}}/>;
  });
}

function GridY({ticks, y, x1, x2, format}) {
  return ticks.map(t => <g key={t}><line className="rp-grid" x1={x1} x2={x2} y1={y(t)} y2={y(t)}/>
    <text className="rp-axis" x={x1 - 8} y={y(t) + 4} textAnchor="end">{format(t)}</text></g>);
}

// Compliance (area) above output (stacked columns), sharing the time axis and the cursor.
export function TrendChart({trend, overall}) {
  const [ref, width] = useWidth();
  const {rows: data, note} = trimTrend(trend);
  const cursor = useCursor(data.length);
  const gid = useId().replace(/:/g, '');
  const L = 46, R = 14, rateTop = 34, rateH = 168, barTop = rateTop + rateH + 46, barH = 118, base = barTop + barH, height = base + 28;
  const w = width - L - R, band = w / Math.max(1, data.length), xc = i => L + (i + 0.5) * band;
  const y = v => rateTop + (1 - v) * rateH;
  const ticks = ticksTo(Math.max(0, ...data.map(d => d.cycles)), 3, true), scale = barH / ticks.at(-1);
  const bar = clamp(band - 4, 2, 26);
  const runs = rateRuns(data), known = runs.flat();
  const labels = data.map(d => bucketLabel(d.bucket, data));
  const every = Math.ceil(data.length / Math.max(1, Math.floor(w / Math.max(52, ...labels.map(l => l.length * 8 + 14)))));
  const last = known.at(-1), low = known.reduce((m, i) => (m === null || data[i].compliance < data[m].compliance ? i : m), null);
  const at = cursor.index, d = at === null ? null : data[at];
  const move = e => { const box = ref.current.getBoundingClientRect();
    cursor.point(clamp(Math.floor((e.clientX - box.left - L) / band), 0, data.length - 1)); };
  return <><div className="rp-legend"><Swatch color="var(--accent)">合规率</Swatch>
    {['ok', 'review', 'ng'].map(k => <Swatch key={k} color={RESULT_COLORS[k]}>{RESULT_NAMES[k]}</Swatch>)}</div>
    <div className="rp-chart" ref={ref} {...cursor.props} onMouseMove={move}
      aria-label={`合规率和产量趋势，${data.length} 个时段，本期整体合规率 ${pct(overall)}。按左右方向键逐个查看`}>
      <svg width={width} height={height} aria-hidden="true">
        <defs><linearGradient id={gid} x1="0" x2="0" y1="0" y2="1"><stop offset="0" className="rp-area-top"/>
          <stop offset="1" className="rp-area-end"/></linearGradient></defs>
        <text className="rp-cap" x={0} y={14}>合规率</text><text className="rp-cap" x={0} y={barTop - 16}>产量（轮）</text>
        {at !== null && <rect className="rp-hover" x={L + at * band} y={rateTop} width={band} height={base - rateTop}/>}
        <GridY ticks={[0, 0.5, 1]} y={y} x1={L} x2={width - R} format={t => `${t * 100}%`}/>
        <GridY ticks={ticks} y={v => base - v * scale} x1={L} x2={width - R} format={t => t}/>
        {runs.map(run => run.length > 1 ? <g key={run[0]}>
          <path fill={`url(#${gid})`} d={`M${xc(run[0])} ${y(0)}${run.map(i => `L${xc(i)} ${y(data[i].compliance)}`).join('')}L${xc(run.at(-1))} ${y(0)}Z`}/>
          <polyline className="rp-line" points={run.map(i => `${xc(i)},${y(data[i].compliance)}`).join(' ')}/></g> :
          <g key={run[0]}><line className="rp-stem" x1={xc(run[0])} x2={xc(run[0])} y1={y(0)} y2={y(data[run[0]].compliance)}/>
            <circle className="rp-dot" cx={xc(run[0])} cy={y(data[run[0]].compliance)} r={4.5}/></g>)}
        {overall !== null && <g><line className="rp-ref" x1={L} x2={width - R} y1={y(overall)} y2={y(overall)}/>
          <text className="rp-label rp-halo" x={L + 6} y={y(overall) - 7}>本期整体 {pct(overall)}</text></g>}
        {last !== undefined && known.length > 1 && <circle className="rp-dot" cx={xc(last)} cy={y(data[last].compliance)} r={4.5}/>}
        {[...new Set([last, low])].filter(i => i !== undefined && i !== null && known.length > 1 && xc(i) > L + 150).map(i =>
          <text key={i} className="rp-label rp-halo strong" x={Math.min(xc(i), width - R)} y={i === low && i !== last ? y(data[i].compliance) + 20 : y(data[i].compliance) - 11}
            textAnchor={xc(i) > width - 40 ? 'end' : 'middle'}>{pct(data[i].compliance)}</text>)}
        {data.map((b, i) => <g key={b.bucket}><Stack x={xc(i) - bar / 2} base={base} width={bar} scale={scale}
          parts={['ok', 'review', 'ng'].map(k => [RESULT_COLORS[k], k === 'review' ? b.pending : b[k]])}/>
          {(data.length - 1 - i) % every === 0 && <text className="rp-axis" x={xc(i)} y={height - 8} textAnchor="middle">{labels[i]}</text>}</g>)}
        {d && d.compliance !== null && <circle className="rp-dot" cx={xc(at)} cy={y(d.compliance)} r={6}/>}
      </svg>
      <Tip x={d ? xc(at) : 0} y={rateTop + 20} width={width} spoken={cursor.keyed} tip={d && {head: d.bucket,
        rows: d.cycles ? [{color: 'var(--accent)', name: `合规率（合格 ${d.ok} / 已判定 ${d.ok + d.ng}）`, value: pct(d.compliance)},
          ...[['ok', d.ok], ['review', d.pending], ['ng', d.ng]].map(([k, n]) => ({color: RESULT_COLORS[k], name: RESULT_NAMES[k], value: `${n} 轮`}))] : [],
        note: !d.cycles ? '这个时段没有轮记录' : d.compliance === null ? '全部待复核，算不出合规率' : null}}/>
    </div>
    {(note || runs.length > 1) && <p className="rp-note">{note && `${note}。`}{runs.length > 1 && '合规率断开处没有轮记录，或全部待复核。'}</p>}
    <DataTable head={['时段', '合规率', '合格', '不合格', '待复核', '轮数']}
      rows={trend.filter(b => b.cycles).map(b => [b.bucket, pct(b.compliance), b.ok, b.ng, b.pending, b.cycles])}/></>;
}

// Steps that went wrong, most cycles first. Bars share one scale; the rate has its denominator in the header or row.
export function RankBars({rows, onPick, limit = 8}) {
  const [all, setAll] = useState(false);
  const bad = rows.filter(r => r.failed || r.uncertain), shown = all ? rows : bad.slice(0, limit);
  const max = Math.max(1, ...rows.map(r => r.failed + r.uncertain));
  const base = new Set(rows.map(r => r.cycles)).size === 1 ? rows[0].cycles : null;
  const clean = rows.length - bad.length, cut = bad.length - Math.min(bad.length, limit);
  if (!rows.length) return <p className="empty">还没有步骤记录。</p>;
  const label = r => `${r.name}：${r.cycles} 轮里不合格 ${r.failed} 轮（${pct(r.failRate)}），待确认 ${r.uncertain} 轮`;
  const row = r => <>
    <span className="rp-rank-name">{r.name}</span>
    <span className="rp-rank-num"><b>{r.failed}</b> 轮<em>{pct(r.failRate)}{base ? '' : ` / ${r.cycles} 轮`}</em></span>
    <span className="rp-rank-track">
      {r.failed > 0 && <i style={{width: `${r.failed / max * 100}%`, background: RESULT_COLORS.ng}}/>}
      {r.uncertain > 0 && <i style={{width: `${r.uncertain / max * 100}%`, background: RESULT_COLORS.review}}/>}</span>
    <span className="rp-rank-pop" aria-hidden="true">{r.cycles} 轮里：不合格 {r.failed} 轮，待确认 {r.uncertain} 轮
      {(r.failed || r.uncertain) ? <em>{r.failed ? '点击看这一步不合格的轮' : '点击看待复核的轮'}</em> : null}</span></>;
  return <div className="rp-rank">
    <div className="rp-legend"><Swatch color={RESULT_COLORS.ng}>不合格</Swatch><Swatch color={RESULT_COLORS.review}>看不清，待确认</Swatch></div>
    {!bad.length && <p className="rp-good">{rows.length} 个步骤都没有未完成或待确认的记录。</p>}
    <div className="rp-rank-rows">{shown.map(r => r.failed || r.uncertain ?
      <button key={r.key} className="rp-rank-row" aria-label={label(r)} onClick={() => onPick(r)}>{row(r)}</button> :
      <div key={r.key} className="rp-rank-row calm">{row(r)}</div>)}</div>
    <p className="rp-note">{base ? `百分比 = 不合格轮数 ÷ ${base} 轮。` : '百分比 = 不合格轮数 ÷ 含这一步的轮数。'}
      {cut > 0 && !all && `另有 ${cut} 步也出过问题。`}{clean > 0 && bad.length > 0 && `${clean} 步没有出过问题。`}
      {(cut > 0 || clean > 0) && <button className="link" aria-expanded={all} onClick={() => setAll(!all)}>{all ? '收起' : `显示全部 ${rows.length} 步`}</button>}</p>
  </div>;
}

// Plain labelled bars for a few nominal categories. rows: [{key, name, value}]
export function CountBars({rows, unit}) {
  const max = Math.max(1, ...rows.map(r => r.value)), total = rows.reduce((n, r) => n + r.value, 0);
  return <ul className="rp-counts">{rows.map(r => <li key={r.key} title={`${r.name}：${r.value} ${unit}，占 ${pct(r.value / total)}（共 ${total} ${unit}）`}>
    <span>{r.name}</span><i><b style={{width: `${r.value / max * 100}%`}}/></i><strong>{r.value} {unit}</strong></li>)}</ul>;
}

const sum = b => b.ok + b.review + b.ng;

// How long cycles take: qualified ones above, the others below, on the same bins and the same count scale.
export function DurationChart({points}) {
  const [ref, width] = useWidth();
  const h = durationHistogram(points);
  const n = h.ok.bins.length, cursor = useCursor(n * 2);
  const groups = [['合格的轮', h.ok, points.filter(p => p.effective === 'ok')], ['不合格与待复核的轮', h.other, points.filter(p => p.effective !== 'ok')]];
  const L = 40, R = 16, top = 40, plotH = 104, gap = 58, height = top + plotH * 2 + gap + 30, w = width - L - R, band = w / n;
  const ticks = ticksTo(Math.max(1, ...h.ok.bins.map(sum), ...h.other.bins.map(sum)), 3, true), scale = plotH / ticks.at(-1);
  const bar = clamp(band - 2, 1, 40), x = v => L + (v - h.start) / (h.end - h.start) * w;
  const marks = Array.from({length: n + 1}, (_, i) => h.start + i * h.step), every = Math.ceil((n + 1) / Math.max(2, Math.floor(w / 56)));
  const base = g => top + plotH + g * (plotH + gap);
  const cur = cursor.index === null ? null : {g: Math.floor(cursor.index / n), i: cursor.index % n};
  const b = cur && groups[cur.g][1].bins[cur.i];
  const move = e => { const box = ref.current.getBoundingClientRect(), g = e.clientY - box.top > base(0) + gap / 2 ? 1 : 0;
    cursor.point(g * n + clamp(Math.floor((e.clientX - box.left - L) / band), 0, n - 1)); };
  const off = [['更短', 'short'], ['更长', 'long']].map(([word, k]) => [word, [...h.ok[k], ...h.other[k]].sort((p, q) => p - q)]).filter(([, v]) => v.length)
    .map(([word, v]) => `${word}的 ${v.length} 轮：${v.slice(0, 5).map(secs).join('、')}${v.length > 5 ? ' 等' : ''}`);
  return <><div className="rp-legend">{['ok', 'review', 'ng'].map(k => <Swatch key={k} color={RESULT_COLORS[k]}>{RESULT_NAMES[k]}</Swatch>)}</div>
    <div className="rp-chart" ref={ref} {...cursor.props} onMouseMove={move}
      aria-label={`每轮时长分布，合格 ${groups[0][2].length} 轮，其它 ${groups[1][2].length} 轮。按左右方向键逐段查看`}>
      <svg width={width} height={height} aria-hidden="true">{groups.map(([name, g, list], k) => {
        const mid = quantile(list.map(p => p.durationS).sort((p, q) => p - q), 0.5), mx = mid === null ? null : clamp(x(mid), L, width - R);
        return <g key={name}>
          <text className="rp-cap" x={0} y={base(k) - plotH - 24}><tspan className="strong">{name}</tspan>{`  ${list.length} 轮`}</text>
          {cur?.g === k && <rect className="rp-hover" x={L + cur.i * band} y={base(k) - plotH} width={band} height={plotH}/>}
          <GridY ticks={ticks} y={v => base(k) - v * scale} x1={L} x2={width - R} format={t => t}/>
          {g.bins.map((bin, i) => <g key={i}><Stack x={L + i * band + (band - bar) / 2} base={base(k)} width={bar} scale={scale}
            parts={['ok', 'review', 'ng'].map(r => [RESULT_COLORS[r], bin[r]])}/></g>)}
          {mid !== null && <g><line className="rp-ref" x1={mx} x2={mx} y1={base(k) - plotH - 4} y2={base(k)}/>
            <text className="rp-label rp-halo" x={mx > width - 130 ? mx - 6 : mx + 6} y={base(k) - plotH - 4} textAnchor={mx > width - 130 ? 'end' : 'start'}>中位 {mmss(mid)}</text></g>}
          {!list.length && <text className="rp-axis" x={L + w / 2} y={base(k) - plotH / 2} textAnchor="middle">没有这类轮</text>}
          {g.short.length > 0 && <text className="rp-label rp-halo" x={L + 4} y={base(k) - plotH + 16}>◀ 更短 {g.short.length} 轮</text>}
          {g.long.length > 0 && <text className="rp-label rp-halo" x={width - R - 4} y={base(k) - plotH + 16} textAnchor="end">更长 {g.long.length} 轮 ▶</text>}
        </g>; })}
        {marks.map((t, i) => i % every === 0 && <text key={t} className="rp-axis" x={x(t)} y={height - 10} textAnchor="middle">{mmss(t)}</text>)}
      </svg>
      <Tip x={cur ? L + (cur.i + 0.5) * band : 0} y={cur ? base(cur.g) - plotH + 16 : 0} width={width} spoken={cursor.keyed}
        tip={b && {head: `${mmss(b.from)} – ${mmss(b.to)}`, rows: (cur.g ? ['review', 'ng'] : ['ok']).map(k =>
          ({color: RESULT_COLORS[k], name: RESULT_NAMES[k], value: `${b[k]} 轮`}))}}/>
    </div>
    <p className="rp-note">横轴是每轮时长（分:秒），纵轴是轮数，上下两图刻度相同。
      {off.length > 0 && `没有画进柱子的，${off.join('；')}。`}</p></>;
}

const SHAPES = {
  ok: (x, y) => <circle cx={x} cy={y} r={4.5}/>,
  ng: (x, y) => <rect x={x - 4.5} y={y - 4.5} width={9} height={9} rx={1.5}/>,
  review: (x, y) => <path d={`M${x} ${y - 5.5}L${x + 5.5} ${y + 4.5}L${x - 5.5} ${y + 4.5}Z`}/>,
};

// Every cycle over time. Stray durations sit on the top or bottom edge with an arrow and their value.
export function CycleScatter({points, onPick}) {
  const [ref, width] = useWidth();
  const [off, setOff] = useState({});
  const list = points.map(p => ({...p, t: new Date(p.startedAt).getTime()})).filter(p => !off[p.effective]).sort((a, b) => a.t - b.t);
  const cursor = useCursor(list.length, i => onPick(list[i]));
  const times = points.map(p => new Date(p.startedAt).getTime()), t0 = Math.min(...times), span = Math.max(1, Math.max(...times) - t0);
  const [lo, hi] = robustRange(points.map(p => p.durationS)), ticks = timeTicks(lo, hi, 5), a = ticks[0], z = ticks.at(-1);
  const L = 50, R = 16, top = 30, plotH = 252, height = top + plotH + 46, w = width - L - R;
  const x = t => L + 8 + (t - t0) / span * (w - 16), y = v => top + (1 - (v - a) / (z - a)) * plotH;
  const place = p => (p.durationS > hi && p.durationS > z ? {y: top - 10, dir: '▲'} : p.durationS < lo && p.durationS < a ? {y: top + plotH + 12, dir: '▼'} : {y: y(p.durationS)});
  const okMedian = quantile(points.filter(p => p.effective === 'ok').map(p => p.durationS).sort((p, q) => p - q), 0.5);
  const strays = list.filter(p => place(p).dir), cur = cursor.index === null ? null : list[cursor.index];
  const marks = Math.max(2, Math.floor(w / 150) + 1);
  const nearest = e => {
    const box = ref.current.getBoundingClientRect(), mx = e.clientX - box.left, my = e.clientY - box.top;
    let best = null, reach = 26 ** 2;
    list.forEach((p, i) => { const r = (x(p.t) - mx) ** 2 + (place(p).y - my) ** 2; if (r < reach) { reach = r; best = i; } });
    return best;
  };
  return <><div className="rp-legend">{['ok', 'review', 'ng'].map(k => { const n = points.filter(p => p.effective === k).length;
    return <button key={k} className="rp-toggle" aria-pressed={!off[k]} disabled={!n} onClick={() => setOff({...off, [k]: !off[k]})}
      title={off[k] ? '点击显示' : '点击隐藏'}><svg width="14" height="14" style={{fill: RESULT_COLORS[k]}} aria-hidden="true">{SHAPES[k](7, 7)}</svg>{RESULT_NAMES[k]} {n}</button>; })}</div>
    <div className={`rp-chart${cur ? ' can-pick' : ''}`} ref={ref} {...cursor.props} onMouseMove={e => cursor.point(nearest(e))}
      onClick={e => { const i = nearest(e); if (i !== null) onPick(list[i]); }}
      aria-label={`每轮时长随时间的变化，${list.length} 轮。按左右方向键逐轮查看，回车打开该轮`}>
      <svg width={width} height={height} aria-hidden="true">
        <GridY ticks={ticks} y={y} x1={L} x2={width - R} format={mmss}/>
        {Array.from({length: marks}, (_, i) => <text key={i} className="rp-axis" x={L + 8 + i / (marks - 1) * (w - 16)} y={height - 8}
          textAnchor={i === 0 ? 'start' : i === marks - 1 ? 'end' : 'middle'}>{clock(t0 + i / (marks - 1) * span)}</text>)}
        {list.map((p, i) => <g key={p.id} className={`rp-pt${i === cursor.index ? ' on' : ''}`} style={{fill: RESULT_COLORS[p.effective]}}>{SHAPES[p.effective](x(p.t), place(p).y)}</g>)}
        {okMedian !== null && <g><line className="rp-ref" x1={L} x2={width - R} y1={y(okMedian)} y2={y(okMedian)}/>
          <text className="rp-label rp-halo" x={L + 6} y={y(okMedian) - 7}>合格轮中位 {mmss(okMedian)}</text></g>}
        {strays.filter((p, i) => !i || x(p.t) - x(strays[i - 1].t) > 74 || place(p).dir !== place(strays[i - 1]).dir).map(p => { const s = place(p), right = x(p.t) > width - 90;
          return <text key={p.id} className="rp-label rp-halo" x={x(p.t) + (right ? -9 : 9)} y={s.y + 4} textAnchor={right ? 'end' : 'start'}>{s.dir} {mmss(p.durationS)}</text>; })}
        {cur && <g className="rp-pt on" style={{fill: RESULT_COLORS[cur.effective]}}><circle className="rp-ring" cx={x(cur.t)} cy={place(cur).y} r={9}/>
          {SHAPES[cur.effective](x(cur.t), place(cur).y)}</g>}
      </svg>
      <Tip x={cur ? x(cur.t) : 0} y={cur ? place(cur).y : 0} width={width} spoken={cursor.keyed} tip={cur && {head: clock(cur.startedAt),
        rows: [{color: RESULT_COLORS[cur.effective], name: RESULT_NAMES[cur.effective], value: secs(cur.durationS)}], note: '点击或按回车打开这一轮'}}/>
    </div>
    <p className="rp-note">纵轴不从 0 开始，方便看出差别。{strays.length > 0 && `有 ${strays.length} 轮远超常见范围，画在边缘（▲ 更长，▼ 更短），挤在一起的只标第一个。`}</p></>;
}

// Per-step spread: whisker min–max, band P10–P90, tick median. A far maximum is cut at the edge and written out.
export function SpreadRows({rows}) {
  const [ref, width] = useWidth();
  const shown = rows.filter(r => r.n), cursor = useCursor(shown.length), empty = rows.length - shown.length;
  const ticks = ticksTo(spreadLimit(shown), width < 700 ? 4 : 8), max = ticks.at(-1), at = v => `${Math.min(v, max) / max * 100}%`;
  const cur = cursor.index === null ? null : shown[cursor.index], hasStandard = shown.some(r => r.standardS), n1 = v => `${v.toFixed(1)} 秒`;
  const show = (e, i) => cursor.point(i);
  const el = cur && ref.current?.querySelector(`[data-row="${cursor.index}"]`);
  return <><div className="rp-legend"><span className="rp-key"><i className="k-band"/>P10–P90（八成的轮在这里）</span><span className="rp-key"><i className="k-median"/>中位</span>
    <span className="rp-key"><i className="k-whisker"/>最短–最长</span>{hasStandard && <span className="rp-key"><i className="k-standard"/>标准耗时</span>}</div>
    <div className="rp-chart rp-spread" ref={ref} {...cursor.props} aria-label={`各步耗时分布，${shown.length} 步。按上下方向键逐步查看`}>
      <div className="rp-spread-row head" aria-hidden="true"><span/><span className="rp-spread-scale">{ticks.map(t => <em key={t} style={{left: at(t)}}>{t}</em>)}</span><b>中位</b></div>
      {shown.map((r, i) => <div key={r.key} data-row={i} className={`rp-spread-row${i === cursor.index ? ' on' : ''}`} onMouseMove={e => show(e, i)}>
        <span className="rp-spread-name">{r.name}</span>
        <span className="rp-spread-track">{ticks.map(t => <u key={t} style={{left: at(t)}}/>)}
          <i className="s-whisker" style={{left: at(r.min), right: `calc(100% - ${at(r.max)})`}}/>
          <i className="s-band" style={{left: at(r.p10), right: `calc(100% - ${at(r.p90)})`}}/>
          <i className="s-median" style={{left: at(r.median)}}/>
          {r.standardS ? <i className="s-standard" style={{left: at(r.standardS)}}/> : null}
          {r.max > max && <span className="s-over">最长 {r.max.toFixed(0)} 秒 ▶</span>}</span>
        <b>{r.median.toFixed(1)}</b></div>)}
      <Tip x={width * 0.55} y={el ? el.offsetTop + el.offsetHeight + 12 : 0} width={width} spoken={cursor.keyed} tip={cur && {head: cur.name, rows: [
        {name: '中位', value: n1(cur.median)}, {name: 'P10–P90', value: `${cur.p10.toFixed(1)}–${n1(cur.p90)}`}, {name: '最短–最长', value: `${cur.min.toFixed(1)}–${n1(cur.max)}`},
        ...(cur.standardS ? [{name: `标准，超出 ${cur.overStandard} 次`, value: n1(cur.standardS)}] : [])], note: `${cur.n} 次完成`}}/>
    </div>
    <p className="rp-note">单位：秒。耗时从看到这一步开始，到第一次显示完成；没有做完的不计入。
      {shown.some(r => r.max > max) && '个别特别长的只画到边缘，右侧写出最长值。'}{empty > 0 && `另有 ${empty} 步还没有完成记录。`}
      {!hasStandard && '目前没有设标准耗时，所以不画标准线；在工程端的检查项里填写后会显示。'}</p>
    <DataTable head={['步骤', '次数', '最短', 'P10', '中位', 'P90', '最长', ...(hasStandard ? ['标准', '超出次数'] : [])]}
      rows={shown.map(r => [r.name, r.n, ...[r.min, r.p10, r.median, r.p90, r.max].map(v => v.toFixed(1)), ...(hasStandard ? [r.standardS ?? '—', r.overStandard ?? '—'] : [])])}/></>;
}

// A cycle's steps as one small bar code: low = done, full height = not done, middle = needs a look.
export function StepStrip({steps}) {
  return <span className="rp-strip" aria-hidden="true">{steps.map(s => <i key={stepKey(s)} className={`f-${fieldOf(s)}`} title={`${s.name}：${FIELD_NAMES[fieldOf(s)]}`}/>)}</span>;
}

// When each step happened within the cycle. A step without an end gets a start mark only.
export function CycleTimeline({cycle}) {
  const [ref, width] = useWidth();
  const cursor = useCursor(cycle.steps.length);
  const t0 = cycle.window.start_s, end = Math.max(cycle.window.end_s, ...cycle.steps.map(s => s.completedS ?? 0)), span = Math.max(1, end - t0);
  const ticks = timeTicks(0, span, width < 520 ? 3 : 6).filter(t => t <= span), at = v => `${clamp(v / span, 0, 1) * 100}%`;
  const cur = cursor.index === null ? null : cycle.steps[cursor.index];
  const el = cur && ref.current?.querySelector(`[data-row="${cursor.index}"]`);
  const begin = s => s.startS ?? s.completedS, rel = v => mmss(v - t0);
  const words = s => [...(s.startS !== null ? [{name: '开始', value: rel(s.startS)}] : []), ...(s.completedS !== null ? [{name: '完成', value: rel(s.completedS)}] : []),
    ...(s.durationS !== null ? [{name: `用时${s.standardS ? `（标准 ${s.standardS} 秒）` : ''}`, value: secs(s.durationS)}] : [])];
  return <div className="rp-chart rp-gantt" ref={ref} {...cursor.props} aria-label="本轮时间线。按上下方向键逐步查看">
    <div className="rp-gantt-row head" aria-hidden="true"><span/><span className="rp-spread-scale">{ticks.map(t => <em key={t} style={{left: at(t)}}>{mmss(t)}</em>)}</span></div>
    {cycle.steps.map((s, i) => { const f = fieldOf(s), b = begin(s);
      return <div key={stepKey(s)} data-row={i} className={`rp-gantt-row${i === cursor.index ? ' on' : ''}`} onMouseMove={() => cursor.point(i)}>
        <span className="rp-spread-name">{s.name}</span><span className="rp-gantt-track">{ticks.map(t => <u key={t} style={{left: at(t)}}/>)}
          {b === null ? <em>没有看到</em> : s.completedS === null ? <><i className="open" style={{left: at(b - t0), background: FIELD_COLORS[f]}}/>
            <em style={b - t0 > span * 0.6 ? {right: `calc(100% - ${at(b - t0)} + 10px)`, left: 'auto'} : {left: `calc(${at(b - t0)} + 12px)`}}>开始后没有做完</em></> :
            <i className="run" style={{left: at(b - t0), width: at(s.completedS - b), background: FIELD_COLORS[f]}}/>}</span></div>; })}
    <Tip x={width * 0.5} y={el ? el.offsetTop + el.offsetHeight + 12 : 0} width={width} spoken={cursor.keyed}
      tip={cur && {head: cur.name, rows: [{color: FIELD_COLORS[fieldOf(cur)], name: '', value: FIELD_NAMES[fieldOf(cur)]}, ...words(cur)]}}/>
  </div>;
}
