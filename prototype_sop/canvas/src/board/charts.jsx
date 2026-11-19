// Small SVG charts for the board: thin marks, one axis each, hover tooltips, recessive grid.
// Result colours are the status palette and always come with a shape or label (never colour alone).
import React, {useEffect, useRef, useState} from 'react';

export const RESULT_COLORS = {ok: 'var(--good)', ng: 'var(--critical)', review: 'var(--warning)'};

function useWidth() {
  const ref = useRef(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    if (!ref.current) return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width)));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

function Tooltip({tip}) {
  if (!tip) return null;
  return <div className="tip" style={{left: tip.x, top: tip.y}}>{tip.lines.map((l, i) =>
    <div key={i} className={i === 0 ? 'tip-head' : ''}>{l}</div>)}</div>;
}

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map(m => m * p).find(m => m >= v);
}

const PAD = {l: 44, r: 12, t: 10, b: 26};

// Vertical bars over buckets (counts).
export function Bars({data, label, value, format = v => v, height = 180, onPick}) {
  const [ref, width] = useWidth();
  const [tip, setTip] = useState(null);
  const max = niceMax(Math.max(0, ...data.map(value)));
  const w = width - PAD.l - PAD.r, h = height - PAD.t - PAD.b;
  const band = data.length ? w / data.length : w, bar = Math.max(2, Math.min(40, band - 2));
  const ticks = [0, max / 2, max];
  const every = Math.ceil(data.length / Math.max(1, Math.floor(w / 70)));
  return <div className="chart" ref={ref}>
    <svg width={width} height={height} role="img" aria-label={label}>
      {ticks.map(t => <g key={t}><line className="grid" x1={PAD.l} x2={width - PAD.r} y1={PAD.t + h - t / max * h}
        y2={PAD.t + h - t / max * h}/><text className="axis" x={PAD.l - 6} y={PAD.t + h - t / max * h + 4}
        textAnchor="end">{format(t)}</text></g>)}
      {data.map((d, i) => {
        const v = value(d), bh = v / max * h, x = PAD.l + i * band + (band - bar) / 2;
        return <g key={d.bucket ?? i}>
          <rect className="bar" x={x} y={PAD.t + h - bh} width={bar} height={Math.max(0, bh)} rx={Math.min(4, bar / 2)}/>
          <rect className="hit" x={PAD.l + i * band} y={PAD.t} width={band} height={h}
            onMouseMove={e => setTip({x: e.nativeEvent.offsetX + 12, y: e.nativeEvent.offsetY - 10,
              lines: [label(d), format(v)]})} onMouseLeave={() => setTip(null)} onClick={() => onPick?.(d)}/>
          {i % every === 0 && <text className="axis" x={PAD.l + i * band + band / 2} y={height - 8}
            textAnchor="middle">{shortBucket(d.bucket)}</text>}
        </g>;
      })}
    </svg><Tooltip tip={tip}/></div>;
}

function shortBucket(b) { return b ? b.replace(/^\d{4}-/, '').replace(':00', '时') : ''; }

// Line over buckets for a 0–1 rate; gaps where the rate is undefined.
export function RateLine({data, value, label, height = 180}) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState(null);
  const w = width - PAD.l - PAD.r, h = height - PAD.t - PAD.b;
  const x = i => PAD.l + (data.length < 2 ? w / 2 : i / (data.length - 1) * w);
  const y = v => PAD.t + h - v * h;
  const segments = [];
  let current = [];
  data.forEach((d, i) => {
    const v = value(d);
    if (v === null || v === undefined) { if (current.length) segments.push(current); current = []; }
    else current.push([x(i), y(v)]);
  });
  if (current.length) segments.push(current);
  const every = Math.ceil(data.length / Math.max(1, Math.floor(w / 70)));
  const move = e => {
    if (!data.length) return;
    const i = Math.round((e.nativeEvent.offsetX - PAD.l) / (data.length < 2 ? 1 : w / (data.length - 1)));
    setHover(Math.max(0, Math.min(data.length - 1, i)));
  };
  const hv = hover !== null ? data[hover] : null;
  return <div className="chart" ref={ref}>
    <svg width={width} height={height} role="img" aria-label="合规率趋势" onMouseMove={move}
      onMouseLeave={() => setHover(null)}>
      {[0, 0.5, 1].map(t => <g key={t}><line className="grid" x1={PAD.l} x2={width - PAD.r} y1={y(t)} y2={y(t)}/>
        <text className="axis" x={PAD.l - 6} y={y(t) + 4} textAnchor="end">{t * 100}%</text></g>)}
      {segments.map((s, i) => <polyline key={i} className="line" points={s.map(p => p.join(',')).join(' ')}/>)}
      {segments.filter(s => s.length === 1).map((s, i) => <circle key={i} className="dot" cx={s[0][0]} cy={s[0][1]} r={4}/>)}
      {data.map((d, i) => i % every === 0 && <text key={i} className="axis" x={x(i)} y={height - 8}
        textAnchor="middle">{shortBucket(d.bucket)}</text>)}
      {hv && <g><line className="cross" x1={x(hover)} x2={x(hover)} y1={PAD.t} y2={PAD.t + h}/>
        {value(hv) !== null && <circle className="dot" cx={x(hover)} cy={y(value(hv))} r={5}/>}</g>}
    </svg>
    {hv && <Tooltip tip={{x: Math.min(x(hover) + 12, width - 160), y: 8, lines: label(hv)}}/>}
  </div>;
}

// Horizontal stacked bars: failed (critical) then uncertain (warning), one row per step.
export function RankBars({rows, onPick, limit = 10}) {
  const shown = rows.filter(r => r.failed || r.uncertain).slice(0, limit);
  const max = Math.max(1, ...shown.map(r => r.failed + r.uncertain));
  if (!shown.length) return <p className="empty">所选范围内没有不合格或待定的步骤。</p>;
  return <div className="rank">
    <div className="legend"><span><i className="swatch" style={{background: 'var(--critical)'}}/>不合格</span>
      <span><i className="swatch hatch" style={{background: 'var(--warning)'}}/>看不清 / 待定</span></div>
    {shown.map(r => <button key={r.key} className="rank-row" onClick={() => onPick?.(r)}
      title={`${r.name}：不合格 ${r.failed} 轮，待定 ${r.uncertain} 轮，共 ${r.cycles} 轮`}>
      <span className="rank-name">{r.name}</span>
      <span className="rank-track">
        <span className="seg" style={{width: `${r.failed / max * 100}%`, background: 'var(--critical)'}}/>
        <span className="seg hatch" style={{width: `${r.uncertain / max * 100}%`, background: 'var(--warning)'}}/>
      </span>
      <span className="rank-val">{r.failed}{r.uncertain ? ` + ${r.uncertain}` : ''}</span>
    </button>)}
  </div>;
}

// Per-step duration spread: p10–p90 band, median tick, standard marker when the recipe has one.
export function SpreadRows({rows}) {
  const shown = rows.filter(r => r.n);
  if (!shown.length) return <p className="empty">还没有带完成时间的步骤。</p>;
  const max = niceMax(Math.max(...shown.map(r => Math.max(r.max, r.standardS || 0))));
  const at = v => `${v / max * 100}%`;
  return <div className="spread">
    <div className="spread-axis"><span/><span className="spread-scale"><em>0</em><em>{Math.round(max / 2)} 秒</em>
      <em>{Math.round(max)} 秒</em></span><span/></div>
    {shown.map(r => <div key={r.key} className="spread-row"
      title={`${r.name}：${r.n} 次，中位 ${r.median} 秒，P10–P90 ${r.p10}–${r.p90} 秒，最短 ${r.min}，最长 ${r.max}` +
        (r.standardS ? `，标准 ${r.standardS} 秒，超标 ${r.overStandard} 次` : '，未设标准耗时')}>
      <span className="rank-name">{r.name}</span>
      <span className="spread-track">
        <span className="whisker" style={{left: at(r.min), width: at(r.max - r.min)}}/>
        <span className="band" style={{left: at(r.p10), width: at(Math.max(r.p90 - r.p10, max / 200))}}/>
        <span className="median" style={{left: at(r.median)}}/>
        {r.standardS ? <span className="standard" style={{left: at(r.standardS)}}/> : null}
      </span>
      <span className="rank-val">{r.median.toFixed(1)} 秒{r.standardS ? ` / 标 ${r.standardS}` : ''}</span>
    </div>)}
  </div>;
}

const SHAPES = {
  ok: (x, y) => <circle cx={x} cy={y} r={4.5}/>,
  ng: (x, y) => <rect x={x - 4.5} y={y - 4.5} width={9} height={9} rx={1}/>,
  review: (x, y) => <path d={`M${x} ${y - 5.5}L${x + 5.5} ${y + 4.5}L${x - 5.5} ${y + 4.5}Z`}/>,
};

// Cycle durations over time; shape and colour by result.
export function CycleScatter({points, onPick, height = 220}) {
  const [ref, width] = useWidth();
  const [tip, setTip] = useState(null);
  if (!points.length) return <p className="empty">没有轮记录。</p>;
  const times = points.map(p => new Date(p.startedAt).getTime());
  const t0 = Math.min(...times), t1 = Math.max(...times), span = Math.max(1, t1 - t0);
  const max = niceMax(Math.max(...points.map(p => p.durationS)));
  const w = width - PAD.l - PAD.r, h = height - PAD.t - PAD.b;
  const x = t => PAD.l + (t - t0) / span * w, y = v => PAD.t + h - v / max * h;
  return <div className="chart" ref={ref}>
    <svg width={width} height={height} role="img" aria-label="每轮耗时">
      {[0, max / 2, max].map(t => <g key={t}><line className="grid" x1={PAD.l} x2={width - PAD.r} y1={y(t)} y2={y(t)}/>
        <text className="axis" x={PAD.l - 6} y={y(t) + 4} textAnchor="end">{Math.round(t)}s</text></g>)}
      <text className="axis" x={PAD.l} y={height - 8}>{new Date(t0).toLocaleString()}</text>
      <text className="axis" x={width - PAD.r} y={height - 8} textAnchor="end">{new Date(t1).toLocaleString()}</text>
      {points.map((p, i) => <g key={p.id} className="pt" style={{fill: RESULT_COLORS[p.effective]}}
        onMouseMove={e => setTip({x: e.nativeEvent.offsetX + 12, y: e.nativeEvent.offsetY - 10,
          lines: [new Date(p.startedAt).toLocaleString(), `${Math.round(p.durationS)} 秒`, {ok: '合格', ng: '不合格',
            review: '待复核'}[p.effective]]})} onMouseLeave={() => setTip(null)} onClick={() => onPick?.(p)}>
        {SHAPES[p.effective](x(times[i]), y(p.durationS))}
        <circle className="hit" cx={x(times[i])} cy={y(p.durationS)} r={10}/>
      </g>)}
    </svg>
    <div className="legend">{['ok', 'ng', 'review'].map(k => <span key={k}><svg width="14" height="14"
      style={{fill: RESULT_COLORS[k]}}>{SHAPES[k](7, 7)}</svg>{{ok: '合格', ng: '不合格', review: '待复核'}[k]}</span>)}</div>
    <Tooltip tip={tip}/>
  </div>;
}
