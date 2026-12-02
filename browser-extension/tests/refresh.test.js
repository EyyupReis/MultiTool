import assert from 'node:assert/strict';
import {test} from 'node:test';

import {createApi} from '../api.js';
import {createCapture, findRefreshTarget} from '../capture.js';
import {normalizeFilename} from '../core.js';
import {SETTINGS, createFakeChrome, createFakeFetch, noSleep} from './fake-chrome.js';

const MB = 1024 * 1024;
const item = (overrides = {}) => ({
  id: 41,
  url: 'https://dl2.files.example.com/get/Ubuntu-24.04.iso?expires=2',
  finalUrl: 'https://dl2.files.example.com/get/Ubuntu-24.04.iso?expires=2',
  referrer: 'https://files.example.com/ubuntu',
  filename: '',
  mime: 'application/octet-stream',
  totalBytes: 600 * MB,
  state: 'in_progress',
  ...overrides,
});
const record = (overrides = {}) => ({
  id: 'r1',
  url: 'https://dl1.files.example.com/get/Ubuntu-24.04.iso?expires=1',
  filename: 'Ubuntu-24.04.iso',
  kind: 'file',
  status: 'failed',
  total_bytes: 600 * MB,
  ...overrides,
});

test('normalizeFilename: case-insensitive, ignores " (1)" copies and partial suffixes', () => {
  assert.equal(normalizeFilename('Ubuntu-24.04 (1).ISO'), 'ubuntu-24.04.iso');
  assert.equal(normalizeFilename('/home/u/Downloads/ders (12).mp4.crdownload'), 'ders.mp4');
  assert.equal(normalizeFilename('  Rapor(2).pdf '), 'rapor.pdf');
  assert.equal(normalizeFilename('noext (3)'), 'noext');
});

test('refresh target: name + size wins; only failed|paused file records', () => {
  const list = [
    record({id: 'done', status: 'completed'}),
    record({id: 'running', status: 'downloading'}),
    record({id: 'media', kind: 'media'}),
    record({id: 'name-only', total_bytes: null, url: 'https://elsewhere.net/x/Ubuntu-24.04.iso'}),
    record({id: 'best', filename: 'ubuntu-24.04 (1).iso', status: 'paused'}),
  ];
  assert.equal(findRefreshTarget(list, item()).id, 'best');
  assert.equal(findRefreshTarget({downloads: list}, item()).id, 'best', 'wrapped list payloads work too');
});

test('refresh target: name match needs the same host family or a known record size', () => {
  const foreign = record({url: 'https://mirror.other.org/Ubuntu-24.04.iso', total_bytes: null});
  assert.equal(findRefreshTarget([foreign], item({totalBytes: 0})), null);
  const sameFamily = record({total_bytes: null});
  assert.equal(findRefreshTarget([sameFamily], item({totalBytes: 0})).id, 'r1');
  const knownSize = record({url: 'https://mirror.other.org/Ubuntu-24.04.iso', total_bytes: 600 * MB});
  // the server verifies the size and answers 409 on a mismatch
  assert.equal(findRefreshTarget([knownSize], item({totalBytes: 0})).id, 'r1');
});

test('refresh target: equal size only counts on the same host family', () => {
  const renamed = record({filename: 'download.bin'});
  assert.equal(findRefreshTarget([renamed], item()).id, 'r1');
  assert.equal(findRefreshTarget([renamed], item({totalBytes: 0})), null, 'unknown browser size → no size match');
  const otherHost = record({filename: 'download.bin', url: 'https://cdn.other.org/download.bin'});
  assert.equal(findRefreshTarget([otherHost], item()), null);
  assert.equal(findRefreshTarget([], item()), null);
  assert.equal(findRefreshTarget([record()], {url: 'blob:https://a/1'}), null);
});

function setup(routes = {}) {
  const chrome = createFakeChrome({cookies: [{name: 'sid', value: 'abc'}]});
  const fetchImpl = createFakeFetch({
    'GET /api/health': () => ({json: {ok: true}}),
    'GET /api/settings': () => ({json: SETTINGS}),
    'GET /api/downloads': () => ({json: [record({id: 'old'})]}),
    'POST /api/downloads/old/refresh': (body) => ({json: record({id: 'old', status: 'downloading', url: body.url})}),
    'POST /api/downloads': (body) => ({status: 201, json: {id: 'new', filename: 'Ubuntu-24.04.iso', url: body.url}}),
    ...routes,
  });
  const api = createApi({chrome, fetchImpl, sleep: noSleep});
  const capture = createCapture({chrome, api, userAgent: 'UA'});
  return {chrome, fetchImpl, capture};
}

test('capture refreshes the address of a failed record instead of creating a new one', async () => {
  const {chrome, fetchImpl, capture} = setup();
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.captured, true);
  assert.equal(outcome.reason, 'refreshed');
  const [refresh] = fetchImpl.of('POST', '/api/downloads/old/refresh');
  assert.equal(refresh.body.url, item().url);
  assert.deepEqual(refresh.body.headers, {cookie: 'sid=abc', user_agent: 'UA', referer: 'https://files.example.com/ubuntu'});
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
  assert.deepEqual(
    chrome.calls.map((call) => call.name).filter((name) => name.startsWith('downloads.')),
    ['downloads.pause', 'downloads.cancel', 'downloads.erase'],
  );
  assert.equal(
    chrome.callsOf('notifications.create')[0].args[1].message,
    'Adres yenilendi, indirme kaldığı yerden sürüyor: Ubuntu-24.04.iso',
  );
});

test('409 from /refresh falls back to a normal new download', async () => {
  const {chrome, fetchImpl, capture} = setup({
    'POST /api/downloads/old/refresh': () => ({status: 409, json: {detail: 'Boyut uyuşmuyor'}}),
  });
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.reason, 'ok');
  assert.equal(fetchImpl.of('POST', '/api/downloads/old/refresh').length, 1);
  const [post] = fetchImpl.of('POST', '/api/downloads');
  assert.equal(post.body.source, 'capture');
  assert.match(chrome.callsOf('notifications.create')[0].args[1].message, /^MultiTool devraldı/);
});

test('no matching record (or list unavailable) → normal create', async () => {
  const {fetchImpl, capture} = setup({'GET /api/downloads': () => ({status: 500, json: {}})});
  assert.equal((await capture.onCreated(item())).reason, 'ok');
  assert.equal(fetchImpl.of('POST', '/api/downloads/old/refresh').length, 0);
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 1);
});

test('duplicate response: browser copy cancelled + erased once, "zaten indiriliyor" notification', async () => {
  const {chrome, capture} = setup({
    'GET /api/downloads': () => ({json: []}),
    'POST /api/downloads': (body) => ({status: 200, json: {id: 'run', filename: 'Ubuntu-24.04.iso', url: body.url, duplicate: true}}),
  });
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.captured, true);
  assert.equal(outcome.reason, 'already-downloading');
  assert.equal(chrome.callsOf('downloads.cancel').length, 1);
  assert.equal(chrome.callsOf('downloads.erase').length, 1);
  assert.equal(chrome.callsOf('downloads.resume').length, 0);
  assert.equal(
    chrome.callsOf('notifications.create')[0].args[1].message,
    'Bu dosya zaten indiriliyor: Ubuntu-24.04.iso',
  );
});
