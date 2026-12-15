import test from 'node:test';
import assert from 'node:assert/strict';
import {describeEstimate, estimate, formatBytes, formatWindow, localToIso, matchPreset, recordingFromForm,
  summarize} from '../models/recording_model.mjs';

const PRESETS = [
  {id: 'standard', fps: 10, width: 1224, bitrateKbps: 4000, quotaGB: 20, segmentS: 300},
  {id: 'hd', fps: 15, width: null, bitrateKbps: 12000, quotaGB: 200, segmentS: 300},
];

test('estimate storage per hour and quota hours', () => {
  const found = estimate({bitrateKbps: 4000, quotaGB: 20});
  assert.ok(Math.abs(found.gbPerHour - 1.676) < 0.01);
  assert.ok(Math.abs(found.hours - 11.93) < 0.05);
  assert.equal(estimate({}), null);
  assert.equal(describeEstimate({bitrateKbps: 4000, quotaGB: 20}), '约 1.7 GB/小时，配额可存约 12 小时');
  assert.match(describeEstimate({bitrateKbps: 1000, quotaGB: 200}), /天/);
});

test('match preset, custom and off', () => {
  assert.equal(matchPreset(null, PRESETS), 'off');
  assert.equal(matchPreset({enabled: false, fps: 10}, PRESETS), 'off');
  assert.equal(matchPreset({enabled: true, fps: 10, width: 1224, bitrateKbps: 4000, quotaGB: 20, segmentS: 300}, PRESETS), 'standard');
  assert.equal(matchPreset({enabled: true, fps: 15, width: null, bitrateKbps: 12000, quotaGB: 200, segmentS: 300}, PRESETS), 'hd');
  assert.equal(matchPreset({enabled: true, fps: 12, width: 1224, bitrateKbps: 4000, quotaGB: 20, segmentS: 300}, PRESETS), 'custom');
});

test('form to recording section', () => {
  assert.deepEqual(recordingFromForm('off', {}, PRESETS), {enabled: false});
  assert.deepEqual(recordingFromForm('hd', {}, PRESETS),
    {enabled: true, fps: 15, width: null, bitrateKbps: 12000, quotaGB: 200, segmentS: 300});
  assert.deepEqual(recordingFromForm('custom', {fps: '8', width: '', bitrateKbps: '3000.4', quotaGB: '50', segmentS: ''}, PRESETS),
    {enabled: true, fps: 8, width: null, bitrateKbps: 3000, quotaGB: 50});
  assert.throws(() => recordingFromForm('custom', {fps: 'abc'}, PRESETS));
});

test('inbox summary counts a cycle split across segments once', () => {
  const segments = [
    {cycles: [{id: 'a', result: 'ng'}, {id: 'b', result: 'review'}], registered: null},
    {cycles: [{id: 'b', result: 'review'}, {id: 'c', result: 'ok'}], registered: {purpose: 'training'}},
  ];
  assert.deepEqual(summarize(segments), {segments: 2, pending: 1, cycles: 3, byResult: {ng: 1, review: 1, ok: 1}});
  assert.deepEqual(summarize(), {segments: 0, pending: 0, cycles: 0, byResult: {}});
});

test('formatting helpers', () => {
  assert.equal(formatBytes(150 * 1024 ** 2), '150.0 MB');
  assert.equal(formatBytes(3 * 1024 ** 3), '3.00 GB');
  assert.equal(formatWindow([65, 130.5]), '1:05–2:10');
  assert.equal(formatWindow(null), '不在本段');
  assert.match(localToIso('2026-12-15T08:30'), /^2026-12-15T08:30:00[+-]\d\d:\d\d$/);
  assert.equal(localToIso(''), null);
});
