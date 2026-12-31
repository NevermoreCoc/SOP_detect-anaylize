import test from 'node:test';
import assert from 'node:assert/strict';
import {applyBindingAction, classKey, matchObjectClasses, normalizeRecognitionDefaults, staleClasses} from '../pages/config_editor.mjs';

const root = {querySelector: () => null};

test('class names may be numbers or words and compare by normalized text', () => {
  assert.equal(classKey('Torque Wrench'), 'torquewrench');
  assert.equal(classKey('torque_wrench'), 'torquewrench');
  assert.equal(classKey(' 5 '), '5');
});

test('switching model keeps bound classes that exist in the new model', () => {
  assert.deepEqual(matchObjectClasses('wrench', '扭力扳手', ['5', '10'], ['0', '5', '10']), ['5', '10']);
  assert.deepEqual(matchObjectClasses('wrench', '扭力扳手', ['5'], ['0', '1']), [],
    'classes from the old model are dropped when the new model does not have them');
});

test('no class table yet keeps current bindings; otherwise auto-matches object id or name', () => {
  assert.deepEqual(matchObjectClasses('nut', '螺母', ['5'], undefined), ['5']);
  assert.deepEqual(matchObjectClasses('nut', '螺母', [], ['tank', 'nut']), ['nut']);
  assert.deepEqual(matchObjectClasses('torqueWrench', '扭力扳手', [], ['torque_wrench', 'tank']), ['torque_wrench']);
  assert.deepEqual(matchObjectClasses('coupling', '接头', [], ['0', '1', '5']), [], 'numeric class names cannot auto-match');
  assert.deepEqual(matchObjectClasses('pen', '油漆笔', ['5'], ['paint_pen', 'paintCan']), [],
    'old numeric class is dropped and no same-name class exists');
});

test('stale classes are reported when the class table is known', () => {
  assert.deepEqual(staleClasses(['5', '99'], ['0', '5']), ['99']);
  assert.deepEqual(staleClasses(['5'], undefined), []);
});

test('recognition defaults are repaired when the draft lacks ratio or clock', () => {
  const published = {models: {yolov11m: {kind: 'detector'}, parts: {kind: 'detector'}, pose: {kind: 'keypoints'}},
    recognitionDefaults: {factsClock: 'parts'}};
  const draft = {models: published.models, recognitionDefaults: {debounceFrames: 2}};
  normalizeRecognitionDefaults(draft, published);
  assert.equal(draft.recognitionDefaults.factsClock, 'parts', 'prefer the published clock');
  assert.equal(draft.recognitionDefaults.maxGripDistanceRatio, 0.05);
  const broken = {models: published.models, recognitionDefaults: {factsClock: 'gone', maxGripDistanceRatio: 0.1}};
  normalizeRecognitionDefaults(broken, {recognitionDefaults: {factsClock: 'gone'}});
  assert.equal(broken.recognitionDefaults.factsClock, 'yolov11m', 'fall back to the first detector slot');
  assert.equal(broken.recognitionDefaults.maxGripDistanceRatio, 0.1);
});

test('toggle-class binds and unbinds in model order and drops stale bindings', () => {
  const recipe = {objects: {nut: '螺母'}};
  const binding = {objects: {nut: {model: 'parts', classes: ['99']}}};
  const ctx = {recipe, binding, classes: {parts: ['tank', 'nut', 'torque_wrench']}};
  const el = cls => ({dataset: {obj: 'nut', cls}});
  applyBindingAction('toggle-class', el('nut'), ctx, root);
  assert.deepEqual(binding.objects.nut.classes, ['nut'], 'stale 99 is removed on the first click');
  applyBindingAction('toggle-class', el('tank'), ctx, root);
  assert.deepEqual(binding.objects.nut.classes, ['tank', 'nut'], 'kept in the model class order');
  applyBindingAction('toggle-class', el('nut'), ctx, root);
  assert.deepEqual(binding.objects.nut.classes, ['tank']);
});
