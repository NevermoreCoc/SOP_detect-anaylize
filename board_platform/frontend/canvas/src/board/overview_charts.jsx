// Charts of the overview page (hand-written SVG at the measured width, so text is never stretched).
// All share one frame: hover or arrow keys pick a column, the tooltip lists its values.
import React, {useEffect, useId, useRef, useState} from 'react';
import {mmss, pct, RESULT_NAMES} from './api.js';
import {bucketLabel, countTop, labelEvery, secondsTop, segments} from './overview_model.js';

export const RESULTS = ['ok', 'ng', 'review'];
const COUNT_OF = {ok: 'ok', ng: 'ng', review: 'pending'};
const PAD = {l: 46, r: 14, t: 18, b: 26};

export function useWidth() {
  const ref = useRef(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

export function ResultLegend() {
  return <div className="ov-legend">{RESULTS.map(k => <span key={k}><i className={`ov-swatch ov-fill-${k}`}/>{RESULT_NAMES[k]}</span>)}</div>;
}

// tick/tip: texts of a row; geometry gets {x(i), y(v), band, plot} and draws the marks; onPick makes columns clickable.
function Plot({rows, height, name, top, ticks, format, tick, tip, onPick, children}) {
  const [ref, width] = useWidth();
  const [at, setAt] = useState(null);
  const w = Math.max(0, width - PAD.l - PAD.r), h = height - PAD.t - PAD.b, band = rows.length ? w / rows.length : w;
  const x = i => PAD.l + (i + 0.5) * band, y = v => PAD.t + h - v / top * h;
  const clamp = i => Math.max(0, Math.min(rows.length - 1, i));
  const indexOf = e => clamp(Math.floor((e.clientX - e.currentTarget.getBoundingClientRect().left - PAD.l) / band));
  const key = e => {
    const step = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (step) { e.preventDefault(); setAt(a => clamp((a ?? rows.length - 1) + step)); }
    if (e.key === 'Escape') setAt(null);
    if (e.key === 'Enter' && at !== null) onPick?.(rows[at]);
  };
  const every = labelEvery(rows.length, w), row = at === null ? null : rows[at];
  return <div className="ov-plot" ref={ref} style={{height}}>
    {width > 0 && <svg width={width} height={height} role="img" tabIndex={0} aria-label={`${name}。左右方向键逐个查看`}
      className={onPick ? 'is-pickable' : undefined} onPointerMove={e => setAt(indexOf(e))} onPointerLeave={() => setAt(null)}
      onFocus={e => { if (e.currentTarget.matches(':focus-visible')) setAt(rows.length - 1); }} onBlur={() => setAt(null)}
      onKeyDown={key} onClick={e => onPick?.(rows[indexOf(e)])}>
      {row && <rect className="ov-hover" x={PAD.l + at * band} y={PAD.t} width={band} height={h}/>}
      {ticks.map(t => <g key={t}><line className={t ? 'ov-grid' : 'ov-base'} x1={PAD.l} x2={width - PAD.r} y1={y(t)} y2={y(t)}/>
        <text className="ov-axis" x={PAD.l - 8} y={y(t) + 4} textAnchor="end">{format(t)}</text></g>)}
      {rows.map((r, i) => (rows.length - 1 - i) % every === 0 &&
        <text key={i} className="ov-axis" x={x(i)} y={height - 7} textAnchor="middle">{tick(r)}</text>)}
      {children({x, y, band, at})}
    </svg>}
    {row && <div className={`ov-tip${x(at) > width / 2 ? ' is-left' : ''}`} style={{left: x(at)}} role="status">
      {tip(row).map((line, i) => <div key={i}>{Array.isArray(line) ?
        <><i className={`ov-swatch ov-fill-${line[0]}`}/>{line[1]}</> : line}</div>)}</div>}
  </div>;
}

const countLines = d => RESULTS.map(k => [k, `${RESULT_NAMES[k]} ${d[COUNT_OF[k]]} 轮`]);

// Compliance per bucket; buckets without a judged cycle break the line. `total` draws the whole period as a reference.
export function RateArea({rows, total, height}) {
  const fill = useId().replace(/:/g, '');
  const runs = segments(rows.map(r => r.compliance)), last = runs.at(-1)?.at(-1), before = runs.at(-1)?.at(-2);
  // The end label goes to the side the line does not come from, and stays inside the plot.
  const below = last && last[1] > 0.12 && (last[1] > 0.9 || (before && before[1] > last[1]));
  return <Plot rows={rows} height={height} name="合规率趋势" top={1} ticks={[0, 0.25, 0.5, 0.75, 1]} format={v => `${v * 100}%`}
    tick={r => bucketLabel(r.bucket)}
    tip={d => [bucketLabel(d.bucket), d.compliance === null ? (d.cycles ? `${d.cycles} 轮都待复核` : '没有轮') :
      `合规率 ${pct(d.compliance)}（合格 ${d.ok} / 已判定 ${d.ok + d.ng}）`]}>
    {({x, y, at}) => <>
      <defs><linearGradient id={fill} x1="0" y1="0" x2="0" y2="1"><stop offset="0" className="ov-stop-a"/>
        <stop offset="1" className="ov-stop-b"/></linearGradient></defs>
      {total !== null && <line className="ov-ref" x1={PAD.l} x2={x(rows.length - 0.5)} y1={y(total)} y2={y(total)}/>}
      {runs.filter(s => s.length > 1).map(s => {
        const line = s.map(([i, v]) => `${x(i)},${y(v)}`).join('L');
        return <g key={s[0][0]}><path d={`M${x(s[0][0])},${y(0)}L${line}L${x(s.at(-1)[0])},${y(0)}Z`} fill={`url(#${fill})`}/>
          <path className="ov-line" d={`M${line}`}/></g>;
      })}
      {runs.flat().filter(([i]) => rows.length <= 24 || i === at || i === last[0] || runs.some(s => s.length === 1 && s[0][0] === i))
        .map(([i, v]) => <circle key={i} className="ov-dot" cx={x(i)} cy={y(v)} r={i === at || i === last[0] ? 5.5 : 4}/>)}
      {last && <text className="ov-mark" x={Math.min(x(last[0]), x(rows.length - 0.5) - 22)} y={y(last[1]) + (below ? 22 : -12)}
        textAnchor="middle">{pct(last[1])}</text>}
    </>}
  </Plot>;
}

// A bar segment; only the free end of a stack is rounded.
function Block({x, y, w, h, round, className}) {
  const r = round ? Math.min(4, h, w / 2) : 0;
  return <path className={className} d={`M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`}/>;
}

// Finished cycles per bucket, stacked by result.
export function OutputBars({rows, height}) {
  const top = countTop(Math.max(0, ...rows.map(r => r.cycles)));
  return <Plot rows={rows} height={height} name="产量" top={top} ticks={[0, top / 2, top]} format={v => v}
    tick={r => bucketLabel(r.bucket)}
    tip={d => [`${bucketLabel(d.bucket)} · ${d.cycles ? `共 ${d.cycles} 轮` : '没有轮'}`, ...(d.cycles ? countLines(d) : [])]}>
    {({x, y, band}) => {
      const w = Math.max(3, Math.min(28, band * 0.62));
      return rows.map((r, i) => {
        let base = 0;
        const parts = RESULTS.filter(k => r[COUNT_OF[k]]);
        return <g key={r.bucket}>{parts.map((k, n) => {
          const from = y(base), to = y(base += r[COUNT_OF[k]]), gap = n ? 2 : 0;
          return <Block key={k} className={`ov-fill-${k}`} x={x(i) - w / 2} y={to} w={w} h={Math.max(1.5, from - to - gap)}
            round={n === parts.length - 1}/>;
        })}
        {r.cycles > 0 && band >= 34 && <text className="ov-mark" x={x(i)} y={y(r.cycles) - 6} textAnchor="middle">{r.cycles}</text>}</g>;
      });
    }}
  </Plot>;
}

// Duration of the latest cycles of one station, coloured by result, against the median of the period.
export function DurationBars({rows, median, height, onPick}) {
  const top = secondsTop(Math.max(...rows.map(r => r.durationS)));
  const when = r => { const d = new Date(r.startedAt); return `${d.getHours()}:${String(d.getMinutes()).padStart(2, '0')}`; };
  return <Plot rows={rows} height={height} name="最近各轮用时" top={top} ticks={[0, top / 2, top]} format={mmss} tick={when} onPick={onPick}
    tip={d => [new Date(d.startedAt).toLocaleString(), [d.effective, `${RESULT_NAMES[d.effective]} · 用时 ${mmss(d.durationS)}`], '点击查看这一轮']}>
    {({x, y, band}) => {
      const w = Math.max(3, Math.min(24, band * 0.66));
      return <>{rows.map((r, i) => <Block key={r.id} className={`ov-fill-${r.effective}`} x={x(i) - w / 2} y={y(r.durationS)} w={w}
        h={y(0) - y(r.durationS)} round/>)}
      {median !== null && <line className="ov-ref" x1={PAD.l} x2={x(rows.length - 0.5)} y1={y(median)} y2={y(median)}/>}</>;
    }}
  </Plot>;
}

// Small compliance line for a table row; the table's numbers carry the values.
export function RateSpark({rows, width = 132, height = 34}) {
  const runs = segments(rows.map(r => r.compliance));
  if (!runs.length) return <span className="muted">—</span>;
  const x = i => 5 + (rows.length < 2 ? 0.5 : i / (rows.length - 1)) * (width - 10), y = v => 5 + (1 - v) * (height - 10);
  const last = runs.at(-1).at(-1);
  const text = runs.flat().slice(-7).map(([i, v]) => `${bucketLabel(rows[i].bucket)} ${pct(v)}`).join('，');
  return <svg className="ov-spark" width={width} height={height} role="img" aria-label={`合规率趋势：${text}`}><title>{text}</title>
    <line className="ov-base" x1={0} x2={width} y1={y(0)} y2={y(0)}/>
    {runs.map(s => (s.length > 1 ? <path key={s[0][0]} className="ov-line" d={`M${s.map(([i, v]) => `${x(i)},${y(v)}`).join('L')}`}/> :
      <circle key={s[0][0]} className="ov-dot" cx={x(s[0][0])} cy={y(s[0][1])} r={3}/>))}
    <circle className="ov-dot" cx={x(last[0])} cy={y(last[1])} r={4}/></svg>;
}

// One whole split by result; the numbers stand beside it.
export function SplitBar({totals}) {
  const parts = RESULTS.filter(k => totals[COUNT_OF[k]]);
  const text = countLines(totals).map(l => l[1]).join('，');
  return <span className="ov-split" role="img" aria-label={text} title={text}>
    {parts.map(k => <i key={k} className={`ov-fill-${k}`} style={{flexGrow: totals[COUNT_OF[k]]}}/>)}</span>;
}

// Horizontal bars with the name on the left and one number at the end.
export function CountBars({rows, unit}) {
  const max = Math.max(1, ...rows.map(r => r.count)), sum = rows.reduce((a, r) => a + r.count, 0);
  return <ul className="ov-bars">{rows.map(r => <li key={r.name} title={`${r.name} ${r.count} ${unit}，占 ${pct(r.count / sum)}`}>
    <span>{r.name}</span><span className="ov-track"><i style={{width: `${r.count / max * 100}%`}}/></span><b>{r.count}</b></li>)}</ul>;
}
