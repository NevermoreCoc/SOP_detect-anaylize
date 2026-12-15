// 录像设置与录像收件箱的纯函数：档位匹配、占用估算、表单 → 配置、收件箱汇总。页面在
// pages/stations_page.mjs（录像卡）与 pages/recordings_page.mjs（收件箱）。

export const FIELDS = ['fps', 'width', 'bitrateKbps', 'quotaGB', 'segmentS'];
export const RESULT_LABELS = {ok: '合格', ng: '不合格', review: '待复核'};
export const PURPOSE_LABELS = {training: '训练', tuning: '调参', test: '测试'};

// 码率（千比特/秒）→ 每小时大致占用（GB），与后端 recording.gb_per_hour 同算法。
export function gbPerHour(bitrateKbps) {
  return bitrateKbps * 1000 / 8 * 3600 / 1024 ** 3;
}

// 一套录像参数的占用估算：每小时多少 GB、配额能存多少小时。
export function estimate(settings) {
  const rate = Number(settings?.bitrateKbps);
  const quota = Number(settings?.quotaGB);
  if (!(rate > 0)) return null;
  const perHour = gbPerHour(rate);
  return {gbPerHour: perHour, hours: quota > 0 ? quota / perHour : null};
}

export function describeEstimate(settings) {
  const found = estimate(settings);
  if (!found) return '';
  const parts = [`约 ${found.gbPerHour.toFixed(1)} GB/小时`];
  if (found.hours !== null) parts.push(`配额可存约 ${found.hours >= 48 ? `${(found.hours / 24).toFixed(1)} 天` : `${found.hours.toFixed(0)} 小时`}`);
  return parts.join('，');
}

// 工位当前的 recording 段对应哪个档位：没开是 off，参数与某档完全一致是该档，否则 custom。
export function matchPreset(recording, presets) {
  if (!recording || recording.enabled !== true) return 'off';
  const found = presets.find(p => FIELDS.every(k => (recording[k] ?? null) === (p[k] ?? null)));
  return found ? found.id : 'custom';
}

// 表单 → 要保存的 recording 段。choice 是 off / 档位 id / custom；fields 是表单里的字符串值。
// 宽度留空表示按相机原尺寸（显式写 null）；其他空值不写，交给 Orin 的缺省值。
export function recordingFromForm(choice, fields, presets) {
  if (choice === 'off') return {enabled: false};
  const preset = presets.find(p => p.id === choice);
  if (preset) {
    const out = {enabled: true};
    for (const k of FIELDS) out[k] = preset[k] ?? null;
    return out;
  }
  const out = {enabled: true};
  for (const k of FIELDS) {
    const raw = String(fields?.[k] ?? '').trim();
    if (raw === '') { if (k === 'width') out.width = null; continue; }
    const value = Number(raw);
    if (!Number.isFinite(value)) throw new Error(`${k} 必须是数字`);
    out[k] = ['width', 'bitrateKbps'].includes(k) ? Math.round(value) : value;
  }
  return out;
}

export function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.round(n / 1024)} KB`;
}

export function formatWindow(window) {
  if (!Array.isArray(window)) return '不在本段';
  const fmt = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  return `${fmt(window[0])}–${fmt(window[1])}`;
}

// 收件箱汇总：段数、未登记段数、按结果统计的轮数（一轮跨两段只算一次）。
export function summarize(segments = []) {
  const cycles = new Map();
  for (const segment of segments) for (const c of segment.cycles || []) cycles.set(c.id, c.result);
  const byResult = {};
  for (const result of cycles.values()) byResult[result] = (byResult[result] || 0) + 1;
  return {segments: segments.length, pending: segments.filter(s => !s.registered).length,
    cycles: cycles.size, byResult};
}

// datetime-local 的值（本地时间，无时区）→ 带本地时区偏移的 ISO 文本，后端按它换算墙钟。
export function localToIso(value) {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? '+' : '-';
  const pad = n => String(Math.floor(Math.abs(n))).padStart(2, '0');
  return `${value.length === 16 ? `${value}:00` : value}${sign}${pad(offset / 60)}:${pad(offset % 60)}`;
}
