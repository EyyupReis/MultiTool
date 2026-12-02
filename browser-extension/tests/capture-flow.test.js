import assert from 'node:assert/strict';
import {test} from 'node:test';

import {createApi} from '../api.js';
import {createCapture, NOTIFICATION_PREFIX} from '../capture.js';
import {SETTINGS, createFakeChrome, createFakeFetch, noSleep} from './fake-chrome.js';

const UA = 'Mozilla/5.0 Test';
const item = (overrides = {}) => ({
  id: 7,
  url: 'https://files.example.com/big/video.mp4?token=x',
  finalUrl: 'https://files.example.com/big/video.mp4?token=x',
  referrer: 'https://example.com/watch',
  filename: '',
  mime: 'video/mp4',
  totalBytes: 300 * 1024 * 1024,
  state: 'in_progress',
  ...overrides,
});

function setup({settings = SETTINGS, createDownload, cookies} = {}) {
  const chrome = createFakeChrome({
    cookies: cookies ?? [
      {name: 'sid', value: 'abc'},
      {name: 'pref', value: 'dark'},
    ],
  });
  const fetchImpl = createFakeFetch({
    'GET /api/health': () => ({json: {ok: true}}),
    'GET /api/settings': () => ({json: settings}),
    'POST /api/downloads':
      createDownload ?? ((body) => ({status: 201, json: {id: 'd1', filename: 'video.mp4', status: 'queued', url: body.url}})),
    'POST /api/app/open': () => ({json: {ok: true}}),
  });
  const api = createApi({chrome, fetchImpl, sleep: noSleep});
  const capture = createCapture({chrome, api, userAgent: UA});
  return {chrome, fetchImpl, api, capture};
}

test('success: pause → POST /api/downloads (capture) → cancel + erase + notification', async () => {
  const {chrome, fetchImpl, capture} = setup();
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.captured, true);

  const order = chrome.calls.map((call) => call.name).filter((name) => name.startsWith('downloads.'));
  assert.deepEqual(order, ['downloads.pause', 'downloads.cancel', 'downloads.erase']);
  assert.deepEqual(chrome.callsOf('downloads.erase')[0].args[0], {id: 7});
  assert.deepEqual(chrome.callsOf('cookies.getAll')[0].args[0], {url: 'https://files.example.com/big/video.mp4?token=x'});

  const [post] = fetchImpl.of('POST', '/api/downloads');
  assert.deepEqual(post.body.headers, {cookie: 'sid=abc; pref=dark', user_agent: UA, referer: 'https://example.com/watch'});
  assert.equal(post.body.mode, 'auto');
  assert.equal(post.body.source, 'capture');
  assert.equal(post.body.url, 'https://files.example.com/big/video.mp4?token=x');
  assert.equal(post.body.page_url, 'https://example.com/watch');
  assert.equal(post.body.filename, 'video.mp4');
  assert.equal(post.init.credentials, 'omit');

  const [note] = chrome.callsOf('notifications.create');
  assert.ok(note.args[0].startsWith(NOTIFICATION_PREFIX));
  assert.equal(note.args[1].message, 'MultiTool devraldı: video.mp4');
});

test('server error: browser download is resumed, never cancelled', async () => {
  const {chrome, capture} = setup({createDownload: () => ({status: 500, json: {detail: 'boom'}})});
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.captured, false);
  assert.equal(outcome.reason, 'failed');
  assert.equal(chrome.callsOf('downloads.pause').length, 1);
  assert.equal(chrome.callsOf('downloads.resume').length, 1);
  assert.equal(chrome.callsOf('downloads.cancel').length, 0);
  assert.equal(chrome.callsOf('downloads.erase').length, 0);
});

test('network failure + MT cannot start: download is resumed', async () => {
  const {chrome, fetchImpl, api, capture} = setup();
  await api.getSettings(); // last known settings: capture enabled
  await api.invalidateSettings();
  fetchImpl.offline();
  chrome.runtime.nativeReply = new Error('Specified native messaging host not found.');
  const outcome = await capture.onCreated(item({id: 8}));
  assert.equal(outcome.captured, false);
  assert.deepEqual(
    chrome.calls.map((call) => call.name).filter((name) => name.startsWith('downloads.')),
    ['downloads.pause', 'downloads.resume'],
  );
});

test('capture disabled on the server: browser download untouched', async () => {
  const {chrome, fetchImpl, capture} = setup({settings: {...SETTINGS, capture: {...SETTINGS.capture, enabled: false}}});
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.reason, 'disabled');
  assert.equal(chrome.calls.filter((call) => call.name.startsWith('downloads.')).length, 0);
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
});

test('pause failure (already finished) leaves it to the browser', async () => {
  const {chrome, fetchImpl, capture} = setup();
  chrome.downloads.pause = async () => {
    throw new Error('Download must be in progress');
  };
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.reason, 'not-pausable');
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
});

test('same download id is only handled once', async () => {
  const {fetchImpl, capture} = setup();
  await Promise.all([capture.onCreated(item()), capture.onCreated(item())]);
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 1);
});

test('skipUrl (Alt+click) keeps the next download of that URL in the browser', async () => {
  const {chrome, fetchImpl, capture} = setup();
  assert.equal(await capture.skipUrl('https://files.example.com/big/video.mp4?token=x'), true);
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.reason, 'skipped');
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
  assert.ok(chrome.storage.session.data.mtCaptureSkip);
});

test('skip entries expire', async () => {
  const chrome = createFakeChrome();
  let clock = 1000;
  const fetchImpl = createFakeFetch({
    'GET /api/settings': () => ({json: SETTINGS}),
    'POST /api/downloads': () => ({status: 201, json: {filename: 'video.mp4'}}),
  });
  const api = createApi({chrome, fetchImpl, sleep: noSleep, now: () => clock});
  const capture = createCapture({chrome, api, now: () => clock});
  await capture.skipUrl('https://files.example.com/big/video.mp4?token=x', 5000);
  clock += 6000;
  assert.equal((await capture.onCreated(item())).captured, true);
});

test('notification click opens the downloads view', async () => {
  const {chrome, fetchImpl, capture} = setup();
  assert.equal(await capture.onNotificationClicked(`${NOTIFICATION_PREFIX}1`), true);
  assert.deepEqual(fetchImpl.of('POST', '/api/app/open')[0].body, {view: 'downloads'});
  assert.equal(chrome.callsOf('notifications.clear').length, 1);
  assert.equal(await capture.onNotificationClicked('other'), false);
});

test('v3.2: the browser "Save as" step waits; captured downloads never get it', async () => {
  const {chrome, capture} = setup();
  const suggested = [];
  const held = capture.onDeterminingFilename(item(), () => suggested.push('suggest'));
  assert.equal(held, true, 'asynchronous suggest');
  // onCreated for the same download shares the one decision (no second POST).
  const outcome = await capture.onCreated(item());
  assert.equal(outcome.captured, false);
  assert.equal(outcome.reason, 'duplicate');
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(suggested, [], 'no browser dialog for a captured download');
  assert.equal(chrome.callsOf('downloads.cancel').length, 1);
});

test('v3.2: downloads left to the browser continue their normal "Save as" step', async () => {
  const {capture} = setup({settings: {...SETTINGS, capture: {...SETTINGS.capture, enabled: false}}});
  const suggested = [];
  const outcome = capture.onCreated(item({id: 9}));
  assert.equal(capture.onDeterminingFilename(item({id: 9}), () => suggested.push('suggest')), true);
  assert.equal((await outcome).captured, false);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(suggested, ['suggest']);
  // Without an item there is nothing to wait for: released at once.
  const late = [];
  assert.equal(capture.onDeterminingFilename(null, () => late.push(1)), false);
  assert.deepEqual(late, [1]);
});
