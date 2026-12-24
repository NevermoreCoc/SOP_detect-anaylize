// Station setup without React: the form of a video source, input checks and multi-step moves of the assignment editor.
// The checks repeat the server's rules (backend/board/station/stations.py) in the words of the form; the server decides.
import {moveStep} from './layout_model.js';

export const SOURCE_KINDS = [
  {kind: 'mvs', name: '工业相机', hint: '海康 MVS，USB3 / 网口直连 Orin'},
  {kind: 'rtsp', name: '网络相机', hint: 'RTSP 地址取流'},
  {kind: 'usb', name: 'USB 摄像头', hint: '插在 Orin 上的普通摄像头'},
  {kind: 'file', name: '本机录像', hint: '循环播放一段录像，用来演示或测试'},
];
export const kindName = kind => SOURCE_KINDS.find(k => k.kind === kind)?.name || kind || '未设置';

// Form fields per kind; what a source holds beyond them (written by the PC) is kept while the kind stays the same.
const FIELDS = {
  mvs: ['serial', 'width', 'height', 'fps', 'exposureUs', 'gain', 'exposureAuto', 'gainAuto'],
  rtsp: ['url', 'credentials', 'transport', 'decoder', 'codec'],
  usb: ['device', 'width', 'height', 'fps', 'fourcc'],
  file: ['video'],
};
const NUMBERS = {mvs: {width: 'int', height: 'int', fps: 'positive', exposureUs: 'positive', gain: 'zero'},
  usb: {width: 'int', height: 'int', fps: 'int'}};
const NUMBER_RULES = {int: [v => Number.isInteger(v) && v > 0, '要填正整数，或留空'],
  positive: [v => v > 0, '要填大于 0 的数，或留空'], zero: [v => v >= 0, '要填不小于 0 的数，或留空']};
const PASSWORD_IN_URL = /rtsp:\/\/[^/{}]*:[^/{}@]+@/;
const PLACEHOLDER = /\{(user|password)\}/;

export function sourceForm(source) {
  const form = {kind: source?.kind || ''};
  for (const key of FIELDS[form.kind] || []) form[key] = source[key] === undefined || source[key] === null ? '' : String(source[key]);
  return form;
}

const text = v => String(v ?? '').trim();

// The source to send. Empty fields are left out: the camera then keeps its own default.
export function sourceOf(form, base = null) {
  const kept = base?.kind === form.kind ? {...base} : {kind: form.kind, ...(form.kind === 'file' ? {loop: true} : {})};
  for (const key of FIELDS[form.kind] || []) delete kept[key];
  if (form.kind === 'file' && base?.video !== form.video) delete kept.videoPath;   // the path of the previous video
  for (const key of FIELDS[form.kind] || []) {
    const value = text(form[key]);
    if (!value) continue;
    const number = NUMBERS[form.kind]?.[key] || (key === 'device' && /^\d+$/.test(value));
    kept[key] = number ? Number(value) : value;
  }
  return kept;
}

// {field: sentence} of what must be corrected before the source can be saved.
export function sourceProblems(form) {
  const found = {};
  if (!FIELDS[form.kind]) return {kind: '请选择视频源类型'};
  for (const [key, rule] of Object.entries(NUMBERS[form.kind] || {})) {
    const [valid, message] = NUMBER_RULES[rule];
    if (text(form[key]) && !(valid(Number(text(form[key]))))) found[key] = message;
  }
  if (form.kind === 'usb') {
    if (!/^(\d+|\/dev\/video\d+)$/.test(text(form.device))) found.device = '填摄像头序号（如 0）或 /dev/video0 这样的路径';
    if (text(form.fourcc) && !/^[A-Za-z0-9]{4}$/.test(text(form.fourcc))) found.fourcc = '要填 4 个字母或数字，如 MJPG';
  }
  if (form.kind === 'rtsp') {
    const url = text(form.url);
    if (!url) found.url = '请填写 RTSP 地址';
    else if (!url.startsWith('rtsp://')) found.url = '地址要以 rtsp:// 开头';
    else if (PASSWORD_IN_URL.test(url)) found.url = '地址里不能写密码，请改成 {user}:{password}';
    const prefix = text(form.credentials);
    if (PLACEHOLDER.test(url) && !prefix) found.credentials = '地址里用了 {user} / {password}，要填环境变量前缀';
    else if (prefix && !/^[A-Z][A-Z0-9_]*$/.test(prefix)) found.credentials = '只能用大写字母、数字和下划线，并以字母开头，如 HIK_STATION40';
  }
  if (form.kind === 'file' && !text(form.video)) found.video = '请选择一段录像';
  return found;
}

export function sourceSummary(source) {
  if (!source?.kind) return '未设置';
  const detail = {mvs: source.serial ? `序列号 ${source.serial}` : '自动选择唯一一台', rtsp: source.url,
    usb: `设备 ${source.device ?? '未填'}`, file: `录像 ${String(source.video || '').slice(0, 8)}`}[source.kind];
  return `${kindName(source.kind)} · ${detail || '未填'}`;
}

export function idProblem(id, stations = []) {
  if (!id) return '请填写工位标识';
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]*$/.test(id)) return '只能用英文字母、数字、- 和 _，并以字母或数字开头';
  if (stations.some(s => s.id.toLowerCase() === id.toLowerCase())) return '这个标识已经有工位在用';
  return null;
}
export function nameProblem(name, label = '工位名称') {
  if (!name.trim()) return `请填写${label}`;
  return name.trim().length > 60 ? `${label}不能超过 60 个字` : null;
}

// Recipe versions by recipe, newest first.
export function recipeGroups(recipes) {
  const groups = new Map();
  for (const r of recipes) groups.set(r.id, [...(groups.get(r.id) || []), r]);
  return [...groups].map(([id, list]) => {
    const versions = [...list].sort((a, b) => b.version - a.version);
    return {id, title: versions[0].title, versions};
  });
}
// A binding without a recipe id can serve any recipe (the server accepts it as well).
export const bindingsFor = (bindings, recipe) => (recipe ? bindings.filter(b => !b.recipeId || b.recipeId === recipe.id) : []);
export const sameVersion = (a, b) => Boolean(a && b) && a.id === b.id && a.version === b.version;

// The form section a server message belongs to, so it can be shown where it is fixed.
export function sectionOf(message) {
  if (/source\.|视频源|录像/.test(message)) return 'source';
  if (/工艺|绑定|上线版本/.test(message)) return 'recipe';
  return /标识|名称|产线/.test(message) ? 'info' : null;
}

// Assignment -------------------------------------------------------------------------------------------------

export const layoutKey = l => JSON.stringify([l.video, l.groups.map(g => [g.id, g.title, g.steps]), [...l.hidden].sort()]);

// Every step in display order, those not on this screen last.
export const orderOf = layout => [...layout.groups.flatMap(g => g.steps), ...layout.hidden];

// Move several steps, keeping their order, in front of the step `before` (end of the group when null).
export function placeSteps(layout, checks, groupId, before = null) {
  const moving = orderOf(layout).filter(c => checks.includes(c));
  const steps = layout.groups.find(g => g.id === groupId)?.steps || [];
  // Dropped on one of the moving steps themselves: the next step that stays is the real anchor.
  const anchor = before === null ? null : steps.slice(steps.indexOf(before)).find(c => !moving.includes(c)) ?? null;
  return moving.reduce((next, check) => {
    const rest = next.groups.find(g => g.id === groupId)?.steps.filter(c => c !== check) || [];
    return moveStep(next, check, groupId, anchor === null ? undefined : rest.indexOf(anchor));
  }, layout);
}

// One place earlier (-1) or later (+1); at the edge of a group the step crosses into the neighbour.
// Returns the same layout when there is nowhere to go.
export function shiftStep(layout, check, by) {
  const at = layout.groups.findIndex(g => g.steps.includes(check));
  if (at < 0) return layout;
  const index = layout.groups[at].steps.indexOf(check) + by;
  if (index >= 0 && index < layout.groups[at].steps.length) return moveStep(layout, check, layout.groups[at].id, index);
  const next = layout.groups[at + by];
  return next ? moveStep(layout, check, next.id, by > 0 ? 0 : undefined) : layout;
}

// A draft edited while the recipe changed: drop steps that are gone, collect new ones in a last group (as the server does).
export function fitLayout(layout, checks) {
  const known = new Set(checks), placed = new Set(orderOf(layout));
  const fresh = checks.filter(c => !placed.has(c));
  const groups = layout.groups.map(g => ({...g, steps: g.steps.filter(c => known.has(c))}));
  if (fresh.length && !groups.some(g => g.id === 'other')) groups.push({id: 'other', title: '其他工步', steps: []});
  return {...layout, hidden: layout.hidden.filter(c => known.has(c)),
    groups: groups.map(g => (g.id === 'other' ? {...g, steps: [...g.steps, ...fresh]} : g))};
}
