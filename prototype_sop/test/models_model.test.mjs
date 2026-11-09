import test from 'node:test';
import assert from 'node:assert/strict';
import {bestMap, boxes, classCounts, comparable, defaultTrainedOn, metricRows, requiredClasses, sizeText, slotFits, slotsUsing, usage} from '../models_model.mjs';

const binding = {
  models: {
    parts: {kind: 'detector', weights: 'outputs/a/fit/weights/last.pt', sha256: 'A', trainedOnVideos: ['v1', 'gone']},
    kp: {kind: 'keypoints', weights: 'outputs/k/fit/weights/last.pt', sha256: 'K'},
    hands: {kind: 'hands', implementation: 'mediapipe'}},
  objects: {wrench: {model: 'parts', classes: ['wrench']}, pen: {model: 'parts', classes: ['pen', 'wrench'], keypoints: 'kp'}}};
const model = (path, kind, sha, classes) => ({path, kind, sha256: sha, exists: true, training: classes ? {classes} : {}});

test('metrics show the best epoch, keypoint models by their pose numbers', () => {
  const box = {metrics: {key: 'mAP50-95(B)', best: {epoch: 5, 'mAP50-95(B)': 0.6, 'mAP50(B)': 0.9, 'precision(B)': 0.8, 'recall(B)': 0.7}}};
  assert.deepEqual(metricRows(box), [['mAP50-95', 0.6], ['mAP50', 0.9], ['精确率', 0.8], ['召回率', 0.7]]);
  const pose = {metrics: {key: 'mAP50-95(P)', best: {'mAP50-95(B)': 0.5, 'mAP50-95(P)': 0.95}}};
  assert.deepEqual(metricRows(pose), [['mAP50-95', 0.95]]);
  assert.equal(bestMap(pose), 0.95);
  assert.deepEqual(metricRows({}), []);
  assert.equal(sizeText(5.4 * (1 << 20)), '5.4 MB');
  assert.equal(sizeText(300), '1 KB');
});

test('a model fits the slots of its kind whose bound classes it has', () => {
  assert.deepEqual(requiredClasses(binding, 'parts'), ['pen', 'wrench']);
  assert.deepEqual(slotFits(binding, model('n.pt', 'detector', 'N', ['wrench', 'pen', 'can'])),
    [{slot: 'parts', ok: true, reason: ''}, {slot: 'kp', ok: false, reason: '需要关键点模型'}], 'hands has no weights to swap');
  assert.equal(slotFits(binding, model('n.pt', 'detector', 'N', ['wrench']))[0].reason, '缺类别 pen');
  assert.equal(slotFits(binding, model('n.pt', 'detector', 'N'))[0].ok, true, 'classes unknown: left to the service');
  assert.equal(slotFits(binding, model('outputs/a/fit/weights/last.pt', 'detector', 'A', ['wrench', 'pen']))[0].reason, '现在用的就是它');
  assert.deepEqual(slotsUsing(binding, model('elsewhere.pt', 'keypoints', 'K')), ['kp'], 'matched by fingerprint too');
});

test('a trial compares with the model it would replace first, then models with the same classes', () => {
  const models = [model('x.pt', 'detector', 'X', ['other']), model('y.pt', 'detector', 'Y', ['wrench', 'pen']),
    model('outputs/a/fit/weights/last.pt', 'detector', 'A', ['wrench', 'pen']), model('k.pt', 'keypoints', 'K2'), {...model('gone.pt', 'detector', 'G'), exists: false}];
  assert.deepEqual(comparable(models, model('n.pt', 'detector', 'N', ['wrench', 'pen']), binding).map(m => m.path),
    ['outputs/a/fit/weights/last.pt', 'y.pt', 'x.pt']);
  assert.deepEqual(comparable(models, models[2], binding).map(m => m.path), ['y.pt', 'x.pt'], 'a model in use compares with look-alikes');
});

test('usage tells what is published from what is only in the draft', () => {
  const draft = structuredClone(binding);
  const a = model('outputs/a/fit/weights/last.pt', 'detector', 'A'), n = model('n.pt', 'detector', 'N');
  assert.deepEqual(usage(a, binding, draft), ['在用：parts']);
  draft.models.parts = {...draft.models.parts, weights: 'n.pt', sha256: 'N'};
  assert.deepEqual(usage(a, binding, draft), ['在用：parts（草稿已替换）']);
  assert.deepEqual(usage(n, binding, draft), ['草稿：parts']);
});

test('overlays are in pixels, and class counts put differences first', () => {
  const found = [{cls: 0, name: 'wrench', conf: 0.9, box: [0.1, 0.2, 0.3, 0.6], points: [[0.5, 0.5, 0.9]]}, {cls: 1, name: 'pen', conf: 0.2, box: [0, 0, 1, 1]}];
  const [b] = boxes(found, 200, 100, 0.25);
  assert.deepEqual([b.x, b.y, b.w, b.h], [20, 20, 40, 40]);
  assert.deepEqual(b.points, [{x: 100, y: 50, c: 0.9}]);
  const results = [{detections: found}, {detections: [found[0], {...found[0]}]}];
  assert.deepEqual(classCounts(results), [{name: 'pen', counts: [1, 0]}, {name: 'wrench', counts: [1, 2]}]);
  assert.deepEqual(classCounts(results, 0.5), [{name: 'wrench', counts: [1, 2]}, {name: 'pen', counts: [0, 0]}]);
});

test('training sources default to the replaced model’s registered recordings', () => {
  assert.deepEqual(defaultTrainedOn(binding, 'parts', [{sha256: 'v1'}, {sha256: 'v2'}]), ['v1']);
  assert.deepEqual(defaultTrainedOn(binding, 'kp', [{sha256: 'v1'}]), []);
});
