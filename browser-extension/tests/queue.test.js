import assert from 'node:assert/strict';
import {test} from 'node:test';

import {createApi} from '../api.js';
import {queueSummary, statsLine} from '../core.js';
import {createFakeChrome, createFakeFetch, noSleep} from './fake-chrome.js';

const GB = 1024 * 1024 * 1024;

test('queue summary counts only in_queue records', () => {
  assert.deepEqual(queueSummary([]), {waiting: 0, running: 0, text: 'Kuyruk boş'});
  const summary = queueSummary([
    {in_queue: true, status: 'paused'},
    {in_queue: true, status: 'queued'},
    {in_queue: true, status: 'downloading'},
    {in_queue: false, status: 'downloading'},
    {in_queue: true, status: 'completed'},
  ]);
  assert.deepEqual(summary, {waiting: 2, running: 1, text: 'Kuyruk: 1 çalışıyor · 2 bekliyor'});
  assert.equal(queueSummary([{in_queue: true, status: 'paused'}]).text, 'Kuyruk: 1 bekliyor');
  assert.equal(queueSummary(null).text, 'Kuyruk boş');
});

test('stats line from GET /api/stats', () => {
  assert.equal(statsLine({today_bytes: 3.2 * GB}), 'Bugün 3,2 GB indirildi');
  assert.equal(statsLine({today_bytes: 0}), 'Bugün henüz indirme yok');
  assert.equal(statsLine(null), '');
});

test('popup calls: start/stop queue, per-item window, stats', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({
    'POST /api/downloads/start-queue': () => ({json: {started: 2}}),
    'POST /api/downloads/stop-queue': () => ({json: {stopped: 1}}),
    'POST /api/downloads/d%2F1/window': () => ({json: {ok: true}}),
    'POST /api/downloads/d1/window': () => ({json: {ok: true}}),
    'GET /api/stats': () => ({json: {today_bytes: GB, week_bytes: 2 * GB}}),
  });
  const api = createApi({chrome, fetchImpl, sleep: noSleep});
  assert.deepEqual(await api.startQueue(), {started: 2});
  assert.deepEqual(await api.stopQueue(), {stopped: 1});
  await api.openWindow('d1');
  assert.equal(fetchImpl.of('POST', '/api/downloads/d1/window').length, 1);
  assert.equal(statsLine(await api.stats()), 'Bugün 1,0 GB indirildi');
  assert.equal(fetchImpl.of('POST', '/api/downloads/start-queue')[0].init.method, 'POST');
});

test('stats and list polling never launch MultiTool; starting the queue may', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({'GET /api/health': () => ({json: {ok: true}})});
  fetchImpl.offline();
  const api = createApi({chrome, fetchImpl, sleep: noSleep, startupTimeoutMs: 10});
  await assert.rejects(api.stats(), (error) => error.offline === true);
  await assert.rejects(api.listDownloads(), (error) => error.offline === true);
  assert.equal(chrome.callsOf('sendNativeMessage').length, 0);
  chrome.runtime.nativeReply = () => {
    fetchImpl.online();
    return {ok: true};
  };
  await assert.rejects(api.startQueue()); // 404 from the fake server after launching
  assert.equal(chrome.callsOf('sendNativeMessage').length, 1);
});
