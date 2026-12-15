// Pure helpers for the background-jobs page: state names, durations and training curves; no DOM.

export const STATES = {queued: ['排队中', 'gray'], running: ['进行中', 'blue'], done: ['完成', 'green'],
  failed: ['失败', 'red'], cancelled: ['已取消', 'gray']};
export const ACTIVE = ['queued', 'running'];

export function duration(job, now = Date.now()) {
  if (!job.startedAt) return '';
  const end = job.endedAt ? Date.parse(job.endedAt) : now;
  const s = Math.max(0, Math.round((end - Date.parse(job.startedAt)) / 1000));
  return s < 60 ? `${s} 秒` : s < 3600 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${Math.floor(s / 3600)} 时 ${Math.floor(s % 3600 / 60)} 分`;
}

// Curves worth drawing from Ultralytics epoch rows: validation quality and the main training loss.
const PREFERRED = [
  ['metrics/mAP50(B)', '框 mAP50'], ['metrics/mAP50-95(B)', '框 mAP50-95'],
  ['metrics/mAP50(P)', '关键点 mAP50'], ['metrics/mAP50-95(P)', '关键点 mAP50-95'],
  ['train/box_loss', '框损失'], ['train/pose_loss', '关键点损失'], ['train/cls_loss', '分类损失'],
];
export function curves(history = []) {
  return PREFERRED.filter(([key]) => history.some(row => typeof row[key] === 'number'))
    .map(([key, label]) => ({key, label, points: history.filter(row => typeof row[key] === 'number').map(row => [row.epoch, row[key]])}));
}

// SVG polyline points for a curve in a w×h box (y grows downwards; a flat curve sits in the middle).
export function polyline(points, w, h, pad = 2) {
  if (!points.length) return '';
  const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const sx = x => (x1 === x0 ? w / 2 : pad + (x - x0) / (x1 - x0) * (w - 2 * pad));
  const sy = y => (y1 === y0 ? h / 2 : pad + (1 - (y - y0) / (y1 - y0)) * (h - 2 * pad));
  return points.map(([x, y]) => `${sx(x).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
}

// Parameter values a new-job form starts with: each param's default, else its first choice.
export function defaults(kind) {
  return Object.fromEntries((kind?.params || []).map(p => [p.name, p.default ?? p.choices?.[0]?.value ?? '']));
}
