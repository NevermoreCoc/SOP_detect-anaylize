import test from 'node:test';
import assert from 'node:assert/strict';
import {curves, defaults, duration, polyline} from '../models/jobs_model.mjs';

test('durations read like a person would say them', () => {
  const at = s => new Date(Date.parse('2026-11-04T10:00:00') + s * 1000).toISOString();
  assert.equal(duration({startedAt: null}), '');
  assert.equal(duration({startedAt: '2026-11-04T10:00:00', endedAt: '2026-11-04T10:00:42'}), '42 秒');
  assert.equal(duration({startedAt: '2026-11-04T10:00:00', endedAt: '2026-11-04T10:03:05'}), '3 分 5 秒');
  assert.equal(duration({startedAt: '2026-11-04T10:00:00'}, Date.parse(at(3725))), '1 时 2 分');
});

test('curves pick validation quality and losses that the rows have', () => {
  const history = [{epoch: 1, 'metrics/mAP50(B)': 0.1, 'train/box_loss': 2}, {epoch: 2, 'metrics/mAP50(B)': 0.4, 'train/box_loss': 1.5},
    {epoch: 3, 'train/box_loss': 1.2}];
  const found = curves(history);
  assert.deepEqual(found.map(c => c.label), ['框 mAP50', '框损失']);
  assert.deepEqual(found[0].points, [[1, 0.1], [2, 0.4]]);
  assert.deepEqual(curves([]), []);
});

test('polyline fits the box and handles flat or single points', () => {
  assert.equal(polyline([[1, 0], [3, 1]], 100, 20, 0), '0.0,20.0 100.0,0.0');
  assert.equal(polyline([[1, 5]], 100, 20), '50.0,10.0');
  assert.equal(polyline([], 100, 20), '');
});

test('form defaults', () => {
  const kind = {params: [{name: 'data', choices: [{value: 'a'}, {value: 'b'}]}, {name: 'epochs', default: 80}, {name: 'x', choices: []}]};
  assert.deepEqual(defaults(kind), {data: 'a', epochs: 80, x: ''});
});
