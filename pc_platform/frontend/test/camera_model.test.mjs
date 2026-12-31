import test from 'node:test';
import assert from 'node:assert/strict';
import {buildSource, cleanSource, connectionFromSource, connectionSummary, protocolOf, sourcePreview}
  from '../models/camera_model.mjs';

test('rtsp keeps url and credentials and drops empty fields', () => {
  const source = cleanSource({kind: 'rtsp', url: ' rtsp://{user}:{password}@1.2.3.4:554/x ',
    credentials: 'HIK_S40', transport: '', decoder: ''});
  assert.equal(source.kind, 'rtsp');
  assert.equal(source.url, 'rtsp://{user}:{password}@1.2.3.4:554/x');
  assert.equal(source.credentials, 'HIK_S40');
  assert.equal('transport' in source, false);
  assert.throws(() => cleanSource({kind: 'rtsp'}), /RTSP 地址/);
});

test('usb coerces numeric device and ignores invalid sizes', () => {
  const source = cleanSource({kind: 'usb', device: '0', width: '1280', height: 'abc', fps: '30', fourcc: 'MJPG'});
  assert.equal(source.device, 0);
  assert.equal(source.width, 1280);
  assert.equal('height' in source, false);
  assert.equal(source.fps, 30);
  assert.equal(source.fourcc, 'MJPG');
  assert.throws(() => cleanSource({kind: 'usb'}), /USB/);
});

test('mvs defaults auto modes and only keeps positive numbers', () => {
  const source = cleanSource({kind: 'mvs', serial: '', width: '2048', gain: '0'});
  assert.equal(source.kind, 'mvs');
  assert.equal('serial' in source, false);
  assert.equal(source.width, 2048);
  assert.equal(source.gain, 0);
  assert.equal(source.exposureAuto, 'continuous');
  assert.equal(source.gainAuto, 'continuous');
});

test('file source requires a video fingerprint and loops', () => {
  const source = cleanSource({kind: 'file', video: 'a'.repeat(64), loop: false});
  assert.equal(source.video, 'a'.repeat(64));
  assert.equal(source.loop, true);
  assert.throws(() => cleanSource({kind: 'file'}), /录像/);
});

test('hikvision connection builds rtsp url and round-trips from source', () => {
  const {source, connection} = buildSource({protocol: 'hik', host: '192.168.1.64', port: '554', channel: '2',
    stream: 'sub', username: 'admin', credentials: 'HIK_S40'});
  assert.equal(source.kind, 'rtsp');
  assert.equal(source.url, 'rtsp://{user}:{password}@192.168.1.64:554/Streaming/Channels/202');
  assert.equal(source.credentials, 'HIK_S40');
  assert.equal(connection.protocol, 'hik');
  assert.equal(connection.channel, 2);
  assert.equal(sourcePreview(connection), source.url);
  const restored = connectionFromSource({source});
  assert.deepEqual(
    [restored.protocol, restored.host, restored.port, restored.channel, restored.stream, restored.credentials],
    ['hik', '192.168.1.64', 554, 2, 'sub', 'HIK_S40']);
});

test('dahua connection builds realmonitor url with channel and subtype', () => {
  const {source, connection} = buildSource({protocol: 'dahua', host: '10.0.0.5', channel: '1',
    stream: 'sub', credentials: 'DAHUA_S40'});
  assert.equal(source.url, 'rtsp://{user}:{password}@10.0.0.5:554/cam/realmonitor?channel=1&subtype=1');
  const restored = connectionFromSource({source});
  assert.equal(restored.protocol, 'dahua');
  assert.equal(restored.stream, 'sub');
  assert.equal(restored.channel, 1);
  assert.equal(protocolOf({source}), 'dahua');
  assert.equal(connectionSummary(connection), '10.0.0.5:554 · 通道 1 子码流');
});

test('hik/dahua connection rejects bad host, port and credentials prefix', () => {
  assert.throws(() => buildSource({protocol: 'hik', host: ''}), /设备 IP/);
  assert.throws(() => buildSource({protocol: 'hik', host: 'rtsp://1.2.3.4/x'}), /只填 IP/);
  assert.throws(() => buildSource({protocol: 'hik', host: '1.2.3.4', port: '70000'}), /端口/);
  assert.throws(() => buildSource({protocol: 'dahua', host: '1.2.3.4', credentials: 'bad-prefix'}), /凭据前缀/);
  const {source} = buildSource({protocol: 'hik', host: '1.2.3.4', credentials: ''});
  assert.equal(source.credentials, 'HIK_CAMERA');
});

test('saved connection wins over legacy source and buildSource covers usb/mvs/file', () => {
  const record = {source: {kind: 'rtsp', url: 'rtsp://1.2.3.4/live'},
    connection: {protocol: 'rtsp', url: 'rtsp://5.6.7.8/live', credentials: 'HIK_X'}};
  assert.equal(connectionFromSource(record).url, 'rtsp://5.6.7.8/live');
  const usb = buildSource({protocol: 'usb', device: '0', width: '1280', fourcc: 'MJPG'});
  assert.deepEqual(usb.source, {kind: 'usb', device: 0, width: 1280, fourcc: 'MJPG'});
  assert.equal(connectionSummary(usb.connection), '设备 0');
  const mvs = buildSource({protocol: 'mvs', serial: 'DA9810489'});
  assert.equal(mvs.source.kind, 'mvs');
  assert.equal(mvs.connection.protocol, 'mvs');
  assert.equal(connectionSummary(mvs.connection), '序列号 DA9810489');
  const file = buildSource({protocol: 'file', video: 'a'.repeat(64)});
  assert.deepEqual(file.source, {kind: 'file', video: 'a'.repeat(64), loop: true});
  assert.throws(() => buildSource({protocol: 'rtsp', url: 'rtsp://{user}:{password}@1.2.3.4/x'}), /凭据前缀/);
});
