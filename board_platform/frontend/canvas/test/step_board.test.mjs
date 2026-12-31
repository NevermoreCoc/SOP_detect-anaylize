import test from 'node:test';
import assert from 'node:assert/strict';
import {arrange} from '../src/board/layout_model.js';
import {ACC, ACC_COLS, accordionPlan, alertList, currentStep, DEFAULT_RATIO, defaultRatio, screenUnit, stagePlan, stripNodes,
  targetText, withTitles} from '../src/board/step_board.js';

const node = (check, field = 'todo', more = {}) => ({check, target: null, field, name: check, title: check, ...more});
const layout = {custom: true, video: 'main', hidden: ['x'], groups: [{id: 'g', title: '甲', steps: ['a', 'b', 'c']}]};
// Groups of the given sizes in the middle of a cycle: steps before number `at` are done and have a key frame.
const groupsAt = (sizes, at) => {
  let n = 0;
  return sizes.map((size, g) => ({id: `g${g}`, nodes: Array.from({length: size}, () => {
    n += 1;
    return {key: `s${n}`, field: n < at ? 'done' : 'todo', frame: n < at ? {url: 'x'} : undefined};
  })}));
};

test('titles come from the recipe steps; a step the station does not know keeps its name', () => {
  const steps = [{check: 'a', target: null, name: '4a 紧固接头', title: '紧固接头'}];
  const [a, b] = withTitles([node('a', 'todo', {name: '4a 紧固接头'}), {check: 'new', name: '9 新步骤'}], steps);
  assert.deepEqual([a.title, a.code, b.title, b.code], ['紧固接头', '4a', '9 新步骤', null]);
});

test('targets are named, never shown as ids', () => {
  const need = '「安装」完成后，用螺母对 接头A、接头B 各做一次「安装」';
  assert.equal(targetText(['p', 'q'], {need}), '接头A、接头B');
  assert.equal(targetText(['q'], {need, reason: '做了一部分，还缺 接头B'}), '接头B');
  assert.equal(targetText(['p'], {need, reason: '等待前置步骤「安装」完成'}), '');   // which of the two is unknown
  assert.equal(targetText(['p'], {need}, {p: '接头A'}), '接头A');
  assert.equal(targetText(['p'], {need: '用酒精对 百洁布 做「倾倒」'}), '百洁布');
  assert.equal(targetText([], {need}), '');
});

test('the step under way comes before steps that may be done; others are listed', () => {
  const next = [{check: 'c', targets: []}, {check: 'a', targets: ['t']}];
  let r = currentStep({next}, arrange(layout, [node('a'), node('b'), node('c')]));
  assert.deepEqual([r.now.check, r.doing, r.targets, r.others.map(n => n.check)], ['a', false, ['t'], ['c']]);
  r = currentStep({next}, arrange(layout, [node('a'), node('b', 'active'), node('c')]));
  assert.deepEqual([r.now.check, r.doing, r.others.length], ['b', true, 2]);
  assert.equal(currentStep(null, arrange(layout, [node('a')])).now, null);
});

test('waiting for other screens names their steps', () => {
  const r = currentStep({next: [{check: 'x', targets: []}]}, arrange(layout, [node('a', 'done'), node('x', 'todo', {title: '贴标'})]));
  assert.deepEqual([r.now, r.elsewhere], [null, ['贴标']]);
});

test('alerts: one entry per step and kind, failed steps of other screens always listed', () => {
  const arranged = arrange(layout, [node('a', 'failed', {title: '标记'}), node('x', 'failed', {title: '贴标', reason: '没做'})]);
  const wrong = message => ({kind: 'wrong_order', label: 'a', target: 't', message});
  const list = alertList([wrong('标记开始前未完成：蘸漆'), wrong('标记开始前未完成：紧固')], arranged);
  assert.deepEqual(list.map(a => [a.kind, a.name, a.away, a.text]),
    [['未完成', '贴标', true, '没做'], ['顺序错误', '标记', false, '标记开始前未完成：蘸漆、紧固']]);
  assert.deepEqual(alertList([wrong('m')], arranged, new Set(['a', 'x'])), []);
  const own = alertList([{kind: 'too_short', label: 'x', target: null, message: 'm'}], arranged);
  assert.deepEqual(own.map(a => [a.kind, a.away]), [['用时过短', true]]);   // not listed twice
});

test('default ratio is 1224/1044 and rotates 90/270 degrees to its reciprocal', () => {
  assert.ok(Math.abs(DEFAULT_RATIO - 1224 / 1044) < 1e-6);
  assert.equal(defaultRatio(0), DEFAULT_RATIO);
  assert.equal(defaultRatio(180), DEFAULT_RATIO);
  assert.ok(Math.abs(defaultRatio(90) - 1044 / 1224) < 1e-6);
  assert.ok(Math.abs(defaultRatio(270) - 1044 / 1224) < 1e-6);
});

test('the picture keeps its shape on every screen and leaves room for the steps', () => {
  for (const [width, height] of [[1920, 1080], [1366, 768], [3840, 2160], [1338, 600], [1080, 1920]]) {
    for (const ratio of [1224 / 1044, 1044 / 1224, 544 / 960, 16 / 9]) for (const video of ['main', 'side']) {
      const unit = screenUnit(width, height, true), p = stagePlan({width, height, ratio, video, unit}), name = `${width}x${height} ${ratio} ${video}`;
      if (height > width) {
        assert.equal(p.mode, 'tall', name);
        assert.ok(p.videoH <= height * 0.48 + 1 && p.videoH * ratio <= width + 2, name);
      } else {
        assert.equal(p.mode, 'wide', name);
        assert.ok(p.videoW / ratio <= height - p.foot + 1 && p.videoW <= width * 0.66 + 1, name);
      }
    }
  }
  const at = {width: 1920, height: 1080, unit: 1, ratio: 1224 / 1044};
  assert.equal(stagePlan({...at, video: 'main'}).videoW, 1171);
  assert.equal(stagePlan({...at, video: 'side'}).videoW, 691);
  assert.equal(stagePlan({...at, video: 'off'}).mode, 'off');
  assert.equal(stagePlan({...at, width: 390, height: 800, video: 'main'}).mode, 'flow');
  assert.equal(stagePlan({...at, width: 390, height: 800, video: 'off'}).mode, 'flow-off');
});

// Height the page really needs for a plan, added up the way station.css lays it out.
function heightOf(groups, plan, current, u) {
  const block = (n, h) => ACC.inner * u + Math.ceil(n / ACC_COLS) * h + (Math.ceil(n / ACC_COLS) - 1) * ACC.rowGap * u;
  return groups.reduce((sum, g) => {
    const line = (ACC.pad + ACC.head) * u, count = g.nodes.length;
    const tucked = plan.tuck ? g.nodes.filter(n => n.key !== current && n.field === 'done').length : 0, rows = count - tucked;
    return sum + {
      now: () => (count > 1 ? line + ACC.inner * u : ACC.pad * u) + (tucked ? (ACC.inner + ACC.tuck) * u : 0) + rows * plan.row + (rows - 1) * ACC.rowGap * u,
      row: () => ACC.pad * u + (g.nodes[0].field === 'todo' ? ACC.head * u : plan.one),
      grid: () => line + block(count, (ACC.tile + ACC.caption) * u),
      strip: () => line + (plan.strip ? ACC.inner * u + plan.strip : 0),
      names: () => line + (plan.names === 'cells' ? block(count, ACC.cell * u) : plan.names ? ACC.names * u : 0),
    }[plan.kinds.get(g.id)]();
  }, (groups.length - 1) * ACC.gap * u);
}

test('the accordion fits any number of steps and groups, and scrolls only when it cannot', () => {
  for (const sizes of [[1], [3], [14], [40], [6, 3, 2, 3], [1, 1, 1, 1, 1, 6, 3], [8, 7, 6, 8], [6, 6, 6, 6, 6, 6, 4]]) {
    const total = sizes.reduce((a, b) => a + b);
    for (const [height, unit] of [[1000, 1], [860, 1], [620, 0.71], [1990, 2]]) for (const at of [1, Math.ceil(total / 2), total, total + 1]) {
      const groups = groupsAt(sizes, at), current = at > total ? null : `s${at}`, name = `${sizes} ${height} ${at}`;
      const plan = accordionPlan({height, groups, current, unit}), used = heightOf(groups, plan, current, unit);
      if (!plan.scroll) assert.ok(used <= height, `${name}: ${used}`);
      else assert.ok(used > height - 6 * unit, `${name}: scrolls although ${used} fits`);
      if (current) assert.equal(plan.kinds.get(groups.find(g => g.nodes.some(n => n.key === current)).id), 'now', name);
    }
  }
  const four = accordionPlan({height: 1000, groups: groupsAt([6, 3, 2, 3], 8), current: 's8'});
  assert.deepEqual([...four.kinds.values()], ['strip', 'now', 'names', 'names']);
  assert.equal(four.scroll, false);
});

test('folded groups keep their key frames in view; groups open by hand; a lone group never folds', () => {
  const groups = groupsAt([6, 3, 2, 3], 8), kinds = more => [...accordionPlan({height: 1000, groups, current: 's8', ...more}).kinds.values()];
  assert.deepEqual(kinds({picked: new Set(['g0', 'g3'])}), ['grid', 'now', 'names', 'grid']);
  assert.deepEqual(kinds({current: 's1'}), ['now', 'strip', 'names', 'names']);
  groups[2].nodes[0].frame = {url: 'x'};   // begun out of turn: its key frame shows although the group is not reached yet
  assert.equal(kinds()[2], 'strip');
  assert.equal(accordionPlan({height: 1000, groups: groupsAt([14], 15)}).kinds.get('g0'), 'grid');
  assert.ok(accordionPlan({height: 1000, groups: groupsAt([6, 3, 2, 3], 15)}).strip > ACC.stripMax * 0.9);   // after a cycle they fill the column
});

test('finished single steps get room for a readable key frame', () => {
  const groups = groupsAt([1, 1, 1, 1, 1, 6, 3], 14);
  assert.ok(accordionPlan({height: 1000, groups, current: 's14'}).one > ACC.head);
  assert.equal(accordionPlan({height: 1000, groups: groupsAt([1, 1, 1], 3), current: 's3'}).one, ACC.oneMax);
});

test('a phone page has no height limit', () => {
  for (const current of ['s8', null]) {
    const p = accordionPlan({height: Infinity, groups: groupsAt([6, 3, 2, 3], 8), current, unit: 0.9});
    assert.ok(Number.isFinite(p.row) && Number.isFinite(p.strip) && !p.scroll);
  }
  assert.equal(accordionPlan({height: 500, groups: []}).scroll, false);
});

test('a long folded group names how many are left out, never a step that needs attention', () => {
  const [{nodes}] = groupsAt([14], 15);
  nodes[12].field = 'failed';
  const {shown, more} = stripNodes(nodes);
  assert.deepEqual([shown.length, more, shown.at(-1).key], [7, 7, 's13']);
  nodes[8].field = 'todo';   // passed over
  assert.deepEqual(stripNodes(nodes).shown.map(n => n.key).slice(-2), ['s9', 's13']);
  assert.deepEqual(stripNodes(nodes.slice(0, 8)).more, 0);
});
