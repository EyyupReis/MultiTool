import assert from 'node:assert/strict';
import {test} from 'node:test';

import {ApiError, BRIDGE_MESSAGE, OFFLINE_MESSAGE, createApi} from '../api.js';
import {API_BASE, NATIVE_HOST} from '../core.js';
import {SETTINGS, createFakeChrome, createFakeFetch} from './fake-chrome.js';

function clock() {
  let time = 0;
  return {
    now: () => time,
    sleep: async (ms) => {
      time += ms;
    },
  };
}

test('requests go to 127.0.0.1:8765 with credentials omitted and no auth headers', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({'POST /api/transcribe': () => ({json: {job: {id: 'j'}}})});
  const api = createApi({chrome, fetchImpl, ...clock()});
  await api.transcribe({url: 'https://example.com/a.mp4'});
  const [request] = fetchImpl.requests;
  assert.equal(request.url, `${API_BASE}/api/transcribe`);
  assert.equal(request.init.credentials, 'omit');
  assert.equal(request.init.cache, 'no-store');
  assert.deepEqual(Object.keys(request.init.headers), ['Content-Type']);
  assert.equal(chrome.callsOf('sendNativeMessage').length, 0);
});

test('network error → native launch → health poll → retry succeeds', async () => {
  const chrome = createFakeChrome();
  let healthChecks = 0;
  const fetchImpl = createFakeFetch({
    'GET /api/health': () => {
      healthChecks += 1;
      return healthChecks < 3 ? {status: 503} : {json: {ok: true}};
    },
    'POST /api/downloads': () => ({status: 201, json: {id: 'd1'}}),
  });
  fetchImpl.offline();
  chrome.runtime.nativeReply = (host, message) => {
    assert.equal(host, NATIVE_HOST);
    assert.deepEqual(message, {command: 'launch'});
    fetchImpl.online(); // the server comes up
    return {ok: true};
  };
  const api = createApi({chrome, fetchImpl, ...clock()});
  const result = await api.createDownload({url: 'https://example.com/a.zip'});
  assert.deepEqual(result, {id: 'd1'});
  assert.equal(chrome.callsOf('sendNativeMessage').length, 1);
  assert.equal(healthChecks, 3);
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 2);
});

test('missing native host gives a clear Turkish error', async () => {
  const chrome = createFakeChrome({nativeReply: new Error('Specified native messaging host not found.')});
  const fetchImpl = createFakeFetch({});
  fetchImpl.offline();
  const api = createApi({chrome, fetchImpl, ...clock()});
  await assert.rejects(api.openApp({view: 'downloads'}), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.offline, true);
    assert.equal(error.message, BRIDGE_MESSAGE);
    return true;
  });
});

test('native host ok but server never becomes healthy → offline error after timeout', async () => {
  const chrome = createFakeChrome({nativeReply: {ok: true}});
  const fetchImpl = createFakeFetch({});
  fetchImpl.offline();
  const time = clock();
  const api = createApi({chrome, fetchImpl, ...time, startupTimeoutMs: 5000});
  await assert.rejects(api.request('/api/downloads'), new RegExp(OFFLINE_MESSAGE.slice(0, 20)));
  assert.ok(time.now() >= 5000);
});

test('concurrent requests share a single launch', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({
    'GET /api/health': () => ({json: {}}),
    'GET /api/downloads': () => ({json: []}),
  });
  fetchImpl.offline();
  chrome.runtime.nativeReply = () => {
    fetchImpl.online();
    return {ok: true};
  };
  const api = createApi({chrome, fetchImpl, ...clock()});
  await Promise.all([api.request('/api/downloads'), api.request('/api/downloads'), api.request('/api/downloads')]);
  assert.equal(chrome.callsOf('sendNativeMessage').length, 1);
});

test('passive requests (launch:false) never start the app', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({});
  fetchImpl.offline();
  const api = createApi({chrome, fetchImpl, ...clock()});
  await assert.rejects(api.listDownloads(), (error) => error.offline === true);
  await assert.rejects(api.getSettings(), (error) => error.offline === true);
  assert.equal(await api.isRunning(), false);
  assert.equal(chrome.callsOf('sendNativeMessage').length, 0);
});

test('HTTP errors surface the server detail and do not launch', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({'POST /api/media/probe': () => ({status: 422, json: {detail: 'Desteklenmeyen adres'}})});
  const api = createApi({chrome, fetchImpl, ...clock()});
  await assert.rejects(api.probe({url: 'https://x'}), (error) => error.status === 422 && error.message === 'Desteklenmeyen adres');
  assert.equal(chrome.callsOf('sendNativeMessage').length, 0);
});

test('settings are cached ~30 s, persisted, and invalidated on demand', async () => {
  const chrome = createFakeChrome();
  const fetchImpl = createFakeFetch({
    'GET /api/settings': () => ({json: SETTINGS}),
    'PUT /api/settings': (body) => ({json: {...SETTINGS, capture: {...SETTINGS.capture, ...body.capture}}}),
  });
  const time = clock();
  const api = createApi({chrome, fetchImpl, ...time});
  assert.equal((await api.getSettings()).transcribe.model, 'medium');
  await api.getSettings();
  assert.equal(fetchImpl.of('GET', '/api/settings').length, 1);
  await time.sleep(31000);
  await api.getSettings();
  assert.equal(fetchImpl.of('GET', '/api/settings').length, 2);
  await api.invalidateSettings();
  await api.getSettings();
  assert.equal(fetchImpl.of('GET', '/api/settings').length, 3);
  assert.equal(chrome.storage.local.data.mtLastSettings.transcribe.model, 'medium');

  const updated = await api.putSettings({capture: {enabled: false}});
  assert.equal(updated.capture.enabled, false);
  assert.deepEqual(fetchImpl.of('PUT', '/api/settings')[0].body, {capture: {enabled: false}});
  assert.equal((await api.getSettings()).capture.enabled, false); // cache refreshed by PUT

  // A fresh API (service worker restart) reuses storage.session's cache.
  const restarted = createApi({chrome, fetchImpl, ...time});
  await restarted.getSettings();
  assert.equal(fetchImpl.of('GET', '/api/settings').length, 3);
});
