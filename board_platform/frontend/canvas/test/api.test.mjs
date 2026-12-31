import test from 'node:test';
import assert from 'node:assert/strict';
import {mmss, secs} from '../src/board/api.js';

test('durations carry into the next minute', () => {
  assert.deepEqual([secs(null), secs(0), secs(59.9), secs(59.97), secs(119.7), secs(125)],
    ['—', '0.0 秒', '59.9 秒', '1 分 00 秒', '2 分 00 秒', '2 分 05 秒']);
  assert.deepEqual([mmss(null), mmss(59.6), mmss(119.7), mmss(61)], ['—', '1:00', '2:00', '1:01']);
});
