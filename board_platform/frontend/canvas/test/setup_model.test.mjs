import test from 'node:test';
import assert from 'node:assert/strict';
import {bindingsFor, fitLayout, idProblem, layoutKey, nameProblem, placeSteps, recipeGroups, sectionOf, shiftStep, sourceForm,
  sourceOf, sourceProblems, sourceSummary} from '../src/board/setup_model.js';

const layout = {video: 'main', hidden: ['z'],
  groups: [{id: 'g1', title: '甲', steps: ['a', 'b', 'c']}, {id: 'g2', title: '乙', steps: ['d']}]};
const steps = l => [...l.groups.map(g => g.steps.join('')), l.hidden.join('')];

test('dragged steps land in front of the step they were dropped on', () => {
  assert.deepEqual(steps(placeSteps(layout, ['a'], 'g1', 'c')), ['bac', 'd', 'z']);
  assert.deepEqual(steps(placeSteps(layout, ['c'], 'g1', 'a')), ['cab', 'd', 'z']);
  assert.deepEqual(steps(placeSteps(layout, ['a'], 'g1')), ['bca', 'd', 'z']);
  assert.deepEqual(steps(placeSteps(layout, ['a'], 'g1', 'a')), ['abc', 'd', 'z']);
});

test('several steps keep their order, also from the hidden list', () => {
  assert.deepEqual(steps(placeSteps(layout, ['z', 'c', 'a'], 'g2', 'd')), ['b', 'aczd', '']);
  assert.deepEqual(steps(placeSteps(layout, ['b', 'a'], null)), ['c', 'd', 'zab']);
  assert.deepEqual(steps(placeSteps(layout, ['b', 'c'], 'g1', 'b')), ['abc', 'd', 'z']);
});

test('shifting crosses group borders and stops at the ends', () => {
  assert.deepEqual(steps(shiftStep(layout, 'b', -1)), ['bac', 'd', 'z']);
  assert.deepEqual(steps(shiftStep(layout, 'c', 1)), ['ab', 'cd', 'z']);
  assert.deepEqual(steps(shiftStep(layout, 'd', -1)), ['abcd', '', 'z']);
  assert.equal(shiftStep(layout, 'a', -1), layout);
  assert.equal(shiftStep(layout, 'z', 1), layout);
});

test('a changed recipe keeps the draft and collects new steps', () => {
  assert.deepEqual(steps(fitLayout(layout, ['a', 'c', 'd', 'n'])), ['ac', 'd', 'n', '']);
  assert.equal(layoutKey(fitLayout(layout, ['a', 'b', 'c', 'd', 'z'])), layoutKey(layout));
});

test('source form round-trips and leaves empty fields out', () => {
  const mvs = {kind: 'mvs', serial: 'DA1', width: 1920, exposureAuto: 'off'};
  assert.deepEqual(sourceOf(sourceForm(mvs), mvs), mvs);
  assert.deepEqual(sourceOf({kind: 'usb', device: '0', width: '', fourcc: 'MJPG'}), {kind: 'usb', device: 0, fourcc: 'MJPG'});
  assert.deepEqual(sourceOf({kind: 'usb', device: '/dev/video2'}).device, '/dev/video2');
});

test('fields the form does not know are kept, but not the path of another video', () => {
  const file = {kind: 'file', video: 'aa', loop: true, videoPath: 'C:/a.mp4'};
  assert.deepEqual(sourceOf(sourceForm(file), file), file);
  assert.deepEqual(sourceOf({kind: 'file', video: 'bb'}, file), {kind: 'file', video: 'bb', loop: true});
  assert.deepEqual(sourceOf({kind: 'rtsp', url: 'rtsp://h/1'}, file), {kind: 'rtsp', url: 'rtsp://h/1'});
});

test('source problems name the field', () => {
  assert.deepEqual(Object.keys(sourceProblems({kind: ''})), ['kind']);
  assert.deepEqual(sourceProblems({kind: 'mvs'}), {});
  assert.deepEqual(Object.keys(sourceProblems({kind: 'mvs', width: '1.5', gain: '-1', fps: '0', exposureUs: 'abc'})).sort(),
    ['exposureUs', 'fps', 'gain', 'width']);
  assert.deepEqual(Object.keys(sourceProblems({kind: 'usb', device: 'cam', fourcc: 'MJ'})).sort(), ['device', 'fourcc']);
  const rtsp = (url, credentials = '') => Object.keys(sourceProblems({kind: 'rtsp', url, credentials}));
  assert.deepEqual(rtsp('http://x'), ['url']);
  assert.deepEqual(rtsp('rtsp://admin:123@10.0.0.2/1'), ['url']);
  assert.deepEqual(rtsp('rtsp://{user}:{password}@10.0.0.2/1'), ['credentials']);
  assert.deepEqual(rtsp('rtsp://{user}:{password}@10.0.0.2/1', 'hik'), ['credentials']);
  assert.deepEqual(rtsp('rtsp://{user}:{password}@10.0.0.2:554/1', 'HIK_40'), []);
  assert.deepEqual(rtsp('rtsp://10.0.0.2:554/1'), []);
  assert.deepEqual(Object.keys(sourceProblems({kind: 'file', video: ''})), ['video']);
  assert.match(sourceSummary({kind: 'usb', device: 0}), /设备 0/);
});

test('identity checks', () => {
  const taken = [{id: 'station40'}];
  assert.equal(idProblem('station41', taken), null);
  for (const bad of ['', '工位', '-a', 'a b', 'Station40']) assert.ok(idProblem(bad, taken), bad);
  assert.ok(nameProblem(' '));
  assert.ok(nameProblem('长'.repeat(61)));
});

test('recipes are grouped with the newest version first, bindings follow the recipe', () => {
  const [g] = recipeGroups([{id: 'r', version: 2, title: 'R'}, {id: 'r', version: 10, title: 'R10'}]);
  assert.deepEqual([g.title, g.versions.map(v => v.version)], ['R10', [10, 2]]);
  const bindings = [{id: 'a', recipeId: 'r'}, {id: 'b', recipeId: 'x'}, {id: 'c', recipeId: null}];
  assert.deepEqual(bindingsFor(bindings, {id: 'r'}).map(b => b.id), ['a', 'c']);
  assert.deepEqual(bindingsFor(bindings, null), []);
});

test('server messages are shown at the section they concern', () => {
  assert.equal(sectionOf('工位标识 a 已经存在'), 'info');
  assert.equal(sectionOf('source.url 必须以 rtsp:// 开头'), 'source');
  assert.equal(sectionOf('工位绑定 b 属于工艺 x，与上线工艺 y 不符'), 'recipe');
  assert.equal(sectionOf('请求失败（500）'), null);
});
