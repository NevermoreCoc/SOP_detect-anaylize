// Which recipe steps a station screen shows, in which groups and order. Display only: Orin still judges every step,
// so a step that is not assigned to this screen must still surface when it goes wrong.
import {fieldOf} from './live_model.js';

const OTHER = {id: 'other', title: '其他工步'};

// Saved or default layout of a station; without one every recipe step goes into a single group.
export function layoutOf(station) {
  if (station?.layout?.groups) return station.layout;
  return {custom: false, video: 'main', hidden: [],
    groups: [{id: 'all', title: '全部工步', steps: [...new Set((station?.steps || []).map(s => s.check))]}]};
}

// failed > confirm > active > done (all) > partial (some done) > todo
export function groupState(nodes) {
  const fields = nodes.map(fieldOf);
  for (const f of ['failed', 'confirm', 'active']) if (fields.includes(f)) return f;
  const done = fields.filter(f => f === 'done').length;
  return done && done === fields.length ? 'done' : done ? 'partial' : 'todo';
}

// Live nodes arranged by the layout. Nodes the layout does not know (a newer recipe) go to a last group, never lost.
// `strays`: steps not assigned to this screen that failed. `shown`: every node on this screen, in display order.
export function arrange(layout, nodes) {
  const place = new Map(), hidden = new Set(layout.hidden || []);
  layout.groups.forEach((g, i) => g.steps.forEach((check, k) => place.set(check, [i, k])));
  const groups = layout.groups.map(g => ({id: g.id, title: g.title, nodes: []}));
  const other = {...OTHER, nodes: []}, away = [];
  for (const n of nodes) {
    if (place.has(n.check)) groups[place.get(n.check)[0]].nodes.push(n);
    else if (hidden.has(n.check)) away.push(n);
    else other.nodes.push(n);
  }
  for (const g of groups) g.nodes.sort((a, b) => place.get(a.check)[1] - place.get(b.check)[1]);
  const used = [...groups, other].filter(g => g.nodes.length).map(g => ({...g, state: groupState(g.nodes),
    done: g.nodes.filter(n => fieldOf(n) === 'done').length}));
  const shown = used.flatMap(g => g.nodes);
  return {groups: used, shown, away, strays: away.filter(n => fieldOf(n) === 'failed'),
    done: shown.filter(n => fieldOf(n) === 'done').length, total: shown.length};
}

// Next steps this screen should ask for; `elsewhere`: the kernel waits only for steps of other screens.
export function nextHere(next, arranged) {
  const here = new Set(arranged.shown.map(n => n.check));
  const mine = (next || []).filter(n => here.has(n.check));
  return {mine, elsewhere: !mine.length && Boolean(next?.length)};
}

// Editing (pure; every function returns a new layout) ---------------------------------------------------------

const without = (layout, check) => ({...layout, hidden: layout.hidden.filter(c => c !== check),
  groups: layout.groups.map(g => ({...g, steps: g.steps.filter(c => c !== check)}))});

// Put a step into a group before position `index` (end when omitted); group null means "not on this screen".
export function moveStep(layout, check, groupId, index = Infinity) {
  const next = without(layout, check);
  if (groupId === null) return {...next, hidden: [...next.hidden, check]};
  return {...next, groups: next.groups.map(g => (g.id !== groupId ? g :
    {...g, steps: [...g.steps.slice(0, index), check, ...g.steps.slice(index)]}))};
}

export function addGroup(layout, title = '新分组') {
  const ids = new Set(layout.groups.map(g => g.id));
  let n = layout.groups.length + 1;
  while (ids.has(`g${n}`)) n++;
  return {...layout, groups: [...layout.groups, {id: `g${n}`, title, steps: []}]};
}
export function renameGroup(layout, id, title) {
  return {...layout, groups: layout.groups.map(g => (g.id === id ? {...g, title} : g))};
}
export function moveGroup(layout, id, by) {
  const groups = [...layout.groups], i = groups.findIndex(g => g.id === id), j = i + by;
  if (i < 0 || j < 0 || j >= groups.length) return layout;
  [groups[i], groups[j]] = [groups[j], groups[i]];
  return {...layout, groups};
}
// Steps of a removed group are not dropped: they become "not on this screen", where the editor still lists them.
export function removeGroup(layout, id) {
  const gone = layout.groups.find(g => g.id === id);
  if (!gone) return layout;
  return {...layout, groups: layout.groups.filter(g => g.id !== id), hidden: [...layout.hidden, ...gone.steps]};
}

// Problems that block saving, as sentences.
export function layoutErrors(layout) {
  const found = [];
  if (!layout.groups.some(g => g.steps.length)) found.push('至少要给本工位分配一个工步');
  if (layout.groups.some(g => !g.title.trim())) found.push('分组名称不能为空');
  return found;
}
