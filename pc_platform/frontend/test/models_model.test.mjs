import test from 'node:test';
import assert from 'node:assert/strict';
import {bestMap, canConvert, colorOf, conversionText, metricRows, objectsUsing, pcFilesText, pending, selectable, sizeText, slotsUsing, targetStateText, usage} from '../models/models_model.mjs';

const binding = {
  models: {
    parts: {kind: 'detector', weights: 'outputs/a/fit/weights/last.pt', sha256: 'A'},
    kp: {kind: 'keypoints', weights: 'outputs/k/fit/weights/last.pt', sha256: 'K'},
    hands: {kind: 'hands', implementation: 'mediapipe'}},
  objects: {wrench: {model: 'parts', classes: ['wrench']}, pen: {model: 'parts', classes: ['pen', 'wrench'], keypoints: 'kp'},
    glove: {model: 'glove2', classes: ['glove']}}};
const model = (path, kind, sha, extra = {}) => ({path, kind, sha256: sha, exists: true, name: path.split('/')[0], training: {}, ...extra});

test('metrics show the best epoch, keypoint models by their pose numbers', () => {
  const box = {metrics: {key: 'mAP50-95(B)', best: {epoch: 5, 'mAP50-95(B)': 0.6, 'mAP50(B)': 0.9, 'precision(B)': 0.8, 'recall(B)': 0.7}}};
  assert.deepEqual(metricRows(box), [['mAP50-95', 0.6], ['mAP50', 0.9], ['精确率', 0.8], ['召回率', 0.7]]);
  const pose = {metrics: {key: 'mAP50-95(P)', best: {'mAP50-95(B)': 0.5, 'mAP50-95(P)': 0.95}}};
  assert.deepEqual(metricRows(pose), [['mAP50-95', 0.95]]);
  assert.equal(bestMap(pose), 0.95);
  assert.deepEqual(metricRows({}), []);
  assert.equal(sizeText(5.4 * (1 << 20)), '5.4 MB');
  assert.equal(sizeText(300), '1 KB');
  assert.match(colorOf(1), /^#[0-9a-f]{6}$/);
});

test('objects only pick library models already converted on an 边缘端', () => {
  const library = [model('outputs/new/fit/weights/last.pt', 'detector', 'N', {converted: ['http://orin:8780']}),
    model('outputs/raw/fit/weights/last.pt', 'detector', 'R'),                       // never sent to an 边缘端
    model('outputs/k/fit/weights/last.pt', 'keypoints', 'K', {converted: ['http://orin:8780']}),
    model('outputs/gone/fit/weights/last.pt', 'detector', 'G', {exists: false, converted: ['http://orin:8780']})];
  assert.deepEqual(selectable('detector', library).map(m => m.path), ['outputs/new/fit/weights/last.pt'],
    'the binding slots are not candidates: only converted library models are');
  assert.deepEqual(selectable('keypoints', library).map(m => m.path), ['outputs/k/fit/weights/last.pt']);
});

test('conversion state is summarized per 边缘端', () => {
  assert.equal(conversionText(model('a.pt', 'detector', 'A')), '还没送到边缘端转换');
  assert.equal(conversionText(model('a.pt', 'detector', 'A', {conversions: {
    'http://a:8780': {state: 'done'}, 'http://b:8780': {state: 'running'}, 'http://c:8780': {state: 'failed'}}})),
    '已转好 1 台 · 1 台转换中 · 1 台未成功');
  assert.equal(conversionText(model('a.pt', 'detector', 'A', {conversions: {
    'http://a:8780': {state: 'files', files: {pt: true}}, 'http://b:8780': {state: 'onnx', files: {pt: false, onnx: true}}}})),
    '2 台已拷贝未转换');
  assert.equal(conversionText(model('a.pt', 'detector', 'A', {conversions: {
    'http://a:8780': {state: 'done'}, 'http://b:8780': {state: 'unknown'}}})), '已转好 1 台 · 1 台连不上');
});

test('target state text tells copied pt / onnx apart and offers convert when pt is there', () => {
  assert.equal(targetStateText({state: 'files', files: {pt: true, onnx: false}, manual: true}), '已拷贝 pt');
  assert.equal(targetStateText({state: 'files', files: {pt: true, onnx: true}, manual: true}), '已拷贝 pt+onnx');
  assert.equal(targetStateText({state: 'onnx', files: {pt: false, onnx: true}, manual: true}), '仅 ONNX（缺 pt）');
  assert.equal(targetStateText({state: 'done'}), '已转好');
  assert.equal(targetStateText({state: 'missing'}), '该边缘端没有');
  assert.equal(targetStateText({state: 'unknown'}), '连不上');
  assert.equal(canConvert({state: 'files', files: {pt: true}}), true);
  assert.equal(canConvert({state: 'failed', files: {pt: true}}), true);
  assert.equal(canConvert({state: 'running', files: {pt: true}}), false);
  assert.equal(canConvert({state: 'done', files: {pt: true}}), false);
  assert.equal(canConvert({state: 'unknown', files: {pt: true}}), false, '连不上时不能触发转换');
  assert.equal(canConvert({state: 'onnx', files: {pt: false, onnx: true}}), false, '只有 onnx 不能触发转换');
});

test('newly uploaded models not converted yet are listed as pending instead of disappearing', () => {
  const fresh = model('models/new/fit/weights/last.pt', 'detector', 'N', {name: 'new', files: {pt: true, onnx: false}, converted: []});
  const done = model('models/old/fit/weights/last.pt', 'detector', 'O', {name: 'old', files: {pt: true, onnx: false}, converted: ['http://orin:8780']});
  const unknown = model('models/loose.pt', null, 'L', {name: 'loose', files: {pt: true, onnx: false}, converted: []});
  assert.deepEqual(selectable('detector', [fresh, done, unknown]).map(m => m.name), ['old']);
  assert.deepEqual(pending('detector', [fresh, done, unknown]).map(m => m.name), ['new', 'loose']);
  assert.deepEqual(pending('keypoints', [fresh, done, unknown]).map(m => m.name), ['loose'],
    '未知类型的拷贝文件也会在关键点模型里提示，转换后自动归类');
});

test('pc files text covers pc-only copies and onnx-only files', () => {
  assert.equal(pcFilesText({exists: true, files: {pt: true, onnx: false}}), 'pt');
  assert.equal(pcFilesText({exists: true, files: {pt: true, onnx: true}}), 'pt + onnx');
  assert.equal(pcFilesText({exists: false, files: {pt: false, onnx: true}}), '仅 onnx（缺 .pt，无法转换）');
  assert.equal(pcFilesText({exists: false, files: {pt: false, onnx: false}}), '无文件');
  const onnxOnly = model('models/only/only.onnx', 'detector', 'O', {exists: false, files: {pt: false, onnx: true}, converted: ['http://orin:8780']});
  assert.deepEqual(selectable('detector', [onnxOnly]), [], '只有 onnx 的模型不能给对象选用');
});

test('a model is matched to slots by path and by fingerprint', () => {
  assert.deepEqual(slotsUsing(binding, model('elsewhere.pt', 'keypoints', 'K')), ['kp'], 'matched by fingerprint too');
  assert.deepEqual(slotsUsing(binding, model('outputs/a/fit/weights/last.pt', 'detector', 'X')), ['parts']);
  assert.deepEqual(slotsUsing(binding, model('n.pt', 'detector', 'N')), []);
  assert.deepEqual(selectable('detector', []), [], 'an empty library offers nothing, even when the binding has slots');
});

test('usage tells what is published from what is only in the draft', () => {
  const draft = structuredClone(binding);
  const a = model('outputs/a/fit/weights/last.pt', 'detector', 'A'), n = model('n.pt', 'detector', 'N');
  assert.deepEqual(objectsUsing(binding, a), ['wrench', 'pen']);
  assert.deepEqual(objectsUsing(binding, model('glove.pt', 'detector', 'gone')), []);
  assert.deepEqual(usage(a, binding, draft), ['在用：wrench', '在用：pen']);
  draft.models.parts = {...draft.models.parts, weights: 'n.pt', sha256: 'N'};
  assert.deepEqual(usage(a, binding, draft), ['在用：wrench（草稿已改）', '在用：pen（草稿已改）']);
  assert.deepEqual(usage(n, binding, draft), ['草稿：wrench', '草稿：pen']);
  draft.models.glove2 = {kind: 'detector', weights: 'n.pt', sha256: 'N'};
  assert.deepEqual(usage(n, binding, draft), ['草稿：wrench', '草稿：pen', '草稿：glove'], 'objects mapped to a new slot show as draft only');
});
