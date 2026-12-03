import assert from 'node:assert/strict';
import {test} from 'node:test';

import {createApi} from '../api.js';
import {registerBackground} from '../background.js';
import {bulkResultText, groupLinks, loadGrab, submitLinks} from '../grab.js';
import {MENU_IDS, MENU_ITEMS, menuAction} from '../menus.js';
import {SETTINGS, createFakeChrome, createFakeFetch, noSleep} from './fake-chrome.js';

const TAB = {id: 3, url: 'https://lms.example.edu/lecture/5', title: 'Ders 5'};
const sender = (overrides = {}) => ({id: 'lebhcafakliahpambbkdkdeocmjiehlk', tab: TAB, url: TAB.url, ...overrides});

function setup(routes = {}) {
  const chrome = createFakeChrome({cookies: [{name: 'sid', value: '1'}], tabs: {3: TAB}});
  const fetchImpl = createFakeFetch({
    'GET /api/health': () => ({json: {ok: true}}),
    'GET /api/settings': () => ({json: SETTINGS}),
    'POST /api/transcribe': () => ({json: {job: {id: 'j1'}, settings_used: {model: 'medium', language: 'tr'}}}),
    'POST /api/downloads': (body) => ({status: 201, json: {id: 'd1', filename: 'l5.mp4', url: body.url}}),
    'POST /api/media/probe': () => ({
      json: {title: 'Ders', direct: false, video: [{id: '1', height: 720, filesize: 1000}], audio: []},
    }),
    ...routes,
  });
  const bg = registerBackground(chrome, {fetchImpl, sleep: noSleep, userAgent: 'UA/1'});
  const message = (body, from = sender()) =>
    new Promise((resolve) => {
      const async = chrome.runtime.onMessage.listeners[0](body, from, resolve);
      if (!async) resolve(undefined);
    });
  return {chrome, fetchImpl, bg, message};
}

test('registers every listener synchronously', () => {
  const {chrome} = setup();
  for (const event of [
    chrome.runtime.onInstalled,
    chrome.runtime.onMessage,
    chrome.contextMenus.onClicked,
    chrome.downloads.onCreated,
    chrome.notifications.onClicked,
    chrome.webRequest.onHeadersReceived,
    chrome.tabs.onRemoved,
  ]) {
    assert.equal(event.listeners.length, 1);
  }
});

test('the video shown now is used, not the one the page was loaded with (YouTube without reload)', async () => {
  const first = 'https://www.youtube.com/watch?v=aaaaaaaaaaa';
  const second = 'https://www.youtube.com/watch?v=bbbbbbbbbbb';
  const {message} = setup();
  const from = (extra) => sender({tab: {id: 3, url: second}, url: first, frameId: 0, ...extra});
  const best = async (body, who) => (await message({type: 'mt:sources', dom: [], perf: [], ...body}, who)).candidates[0].url;
  assert.equal(await best({href: second}, from()), second);
  assert.equal(await best({}, from()), second, 'older script: the tab address of the top frame');
  assert.equal(await best({href: 'https://evil.example/x'}, from()), second, 'another origin is not believed');
  const frame = from({frameId: 7, url: 'https://player.example/embed/1'});
  assert.equal(await best({href: 'https://player.example/embed/2'}, frame), 'https://player.example/embed/2');
});

test('channel / playlist button: one request with the section that is open', async () => {
  const jobs = [];
  const {fetchImpl, message} = setup({
    'POST /api/collections': (body) => {
      jobs.push(body);
      return {status: 202, json: {id: 'c1', status: 'folder', message: 'x'}};
    },
    'GET /api/collections/c1': () => ({json: {id: 'c1', status: 'done', created: 3, message: 'bitti'}}),
  });
  const on = (href) => sender({tab: {id: 3, url: href}, url: 'https://www.youtube.com/', frameId: 0});
  const start = (href, extra) => message({type: 'mt:list-start', href, ...extra}, on(href));
  const reply = await start('https://www.youtube.com/@kanal/shorts', {tab: 'shorts', output: 'audio', height: 720});
  assert.equal(reply.id, 'c1');
  assert.deepEqual(jobs[0], {url: 'https://www.youtube.com/@kanal', tab: 'shorts', output: 'audio', video_height: 720, limit: 0, confirm: true});
  await start('https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLabc&index=2', {output: 'transcript'});
  assert.deepEqual(jobs[1], {url: 'https://www.youtube.com/playlist?list=PLabc', tab: 'all', output: 'transcript', video_height: 0, limit: 0, confirm: true});
  await start('https://www.youtube.com/channel/UCx/about', {tab: 'zzz', output: 'rm -rf', height: 1e9});
  assert.deepEqual(jobs[2], {url: 'https://www.youtube.com/channel/UCx', tab: 'all', output: 'video', video_height: 8640, limit: 0, confirm: true});
  for (const href of ['https://www.youtube.com/watch?v=aaaaaaaaaaa', 'https://www.youtube.com/watch?v=a&list=RDabc',
    'https://www.youtube.com/playlist?list=WL', 'https://www.youtube.com/', 'https://www.youtube.com/feed/subscriptions']) {
    assert.match((await start(href)).error, /liste/, href);
  }
  assert.equal(jobs.length, 3);
  // A mix exists only around a video: both parts are sent, nothing else.
  await start('https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDEMabc_-1&start_radio=1&t=9', {output: 'audio', limit: 25});
  assert.equal(jobs[3].url, 'https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDEMabc_-1');
  assert.equal(jobs[3].limit, 25);
  for (const href of ['https://www.youtube.com/playlist?list=RDabc', 'https://www.youtube.com/watch?v=aaaaaaaaaaa&list=LL']) {
    assert.match((await start(href)).error, /liste/, href);
  }
  assert.equal((await message({type: 'mt:list-status', id: 'c1'}, on('https://www.youtube.com/@kanal'))).status, 'done');
  assert.equal(fetchImpl.of('GET', '/api/collections/c1').length, 1);
  const other = await message({type: 'mt:list-start', href: 'https://evil.example/@kanal'},
    sender({tab: {id: 3, url: 'https://evil.example/@kanal'}, url: 'https://evil.example/@kanal', frameId: 0}));
  assert.match(other.error, /liste/);
});

test('hover preview / mini player: its own address, only from YouTube to YouTube', async () => {
  const {message} = setup();
  const from = (href) => sender({tab: {id: 3, url: href}, url: href, frameId: 0});
  const best = async (page, href) => (await message({type: 'mt:sources', href, page, dom: [], perf: []}, from(href))).candidates[0].url;
  const home = 'https://www.youtube.com/';
  assert.equal(await best('https://www.youtube.com/watch?v=aaaaaaaaaaa&t=3s', home), 'https://www.youtube.com/watch?v=aaaaaaaaaaa');
  assert.equal(await best('https://www.youtube.com/shorts/bbbbbbbbbbb', home), 'https://www.youtube.com/shorts/bbbbbbbbbbb');
  for (const page of ['https://evil.example/watch?v=aaaaaaaaaaa', 'https://www.youtube.com/@kanal', 'javascript:1', '']) {
    assert.equal(await best(page, home), home, page);
  }
  assert.equal(await best('https://www.youtube.com/watch?v=aaaaaaaaaaa', 'https://other.example/x'), 'https://other.example/x');
});

test('list panel: preview before downloading, progress actions on the groups of the job', async () => {
  const seen = [];
  const job = {id: 'c1', status: 'done', groups: ['g1', 'g2'], progress: {status: 'active'}};
  const act = (name) => (body) => { seen.push(name); return {json: {changed: 1, total: 1}}; };
  const {message} = setup({
    'POST /api/collections/preview': (body) => { seen.push(body); return {status: 202, json: {id: 'p1', status: 'listing'}}; },
    'GET /api/collections/c1': () => ({json: job}),
    'POST /api/downloads/groups/g1/pause': act('g1 pause'),
    'POST /api/downloads/groups/g2/pause': act('g2 pause'),
  });
  const on = (href) => sender({tab: {id: 3, url: href}, url: 'https://www.youtube.com/', frameId: 0});
  const send = (body, href = 'https://www.youtube.com/@kanal/shorts') => message({href, ...body}, on(href));
  assert.equal((await send({type: 'mt:list-preview', tab: 'shorts', limit: 25})).id, 'p1');
  assert.deepEqual(seen.shift(), {url: 'https://www.youtube.com/@kanal', tab: 'shorts', limit: 25});
  await send({type: 'mt:list-preview', tab: 'streams', limit: -4});
  assert.deepEqual(seen.shift(), {url: 'https://www.youtube.com/@kanal', tab: 'all', limit: 0}, 'live streams are gone');
  assert.match((await send({type: 'mt:list-preview'}, 'https://www.youtube.com/watch?v=aaaaaaaaaaa')).error, /liste/);
  assert.equal((await send({type: 'mt:list-action', id: 'c1', action: 'pause'})).id, 'c1');
  assert.deepEqual(seen, ['g1 pause', 'g2 pause']);
  assert.match((await send({type: 'mt:list-action', id: 'c1', action: 'window'})).error, /istek/);
});

test('overlay transcribe posts /api/transcribe without a model (server decides)', async () => {
  const {fetchImpl, message} = setup();
  const reply = await message({type: 'mt:transcribe', url: 'https://cdn.example.edu/l5.mp4', title: 'Ders 5'});
  assert.equal(reply.ok, true);
  assert.equal(reply.settings_used.model, 'medium');
  const [post] = fetchImpl.of('POST', '/api/transcribe');
  assert.equal(post.body.url, 'https://cdn.example.edu/l5.mp4');
  assert.equal(post.body.page_url, TAB.url);
  assert.equal(post.body.open_app, true);
  assert.deepEqual(post.body.headers, {cookie: 'sid=1', user_agent: 'UA/1', referer: TAB.url});
  for (const key of ['model', 'language', 'options', 'transcription_profile']) assert.ok(!(key in post.body), key);
});

test('overlay info shows the label of the last used model', async () => {
  const {message} = setup();
  const info = await message({type: 'mt:overlay-info'});
  assert.equal(info.modelLabel, 'Detaylı');
  assert.equal(info.online, true);
  assert.deepEqual(info.defaults, {media_kind: 'video', video_format: 'mp4', audio_format: 'auto', video_height: 0});
});

test('overlay info works offline from the last known settings without launching', async () => {
  const {chrome, fetchImpl, message} = setup();
  await message({type: 'mt:overlay-info'});
  await message({type: 'mt:settings-changed'}, {id: chrome.runtime.id, url: 'chrome-extension://x/popup.html'});
  fetchImpl.offline();
  const info = await message({type: 'mt:overlay-info'});
  assert.equal(info.online, false);
  assert.equal(info.modelLabel, 'Detaylı');
  assert.equal(chrome.callsOf('sendNativeMessage').length, 0);
});

test('probe returns quality options; download sends the media choice', async () => {
  const {fetchImpl, message} = setup();
  const probe = await message({type: 'mt:probe', url: 'https://cdn.example.edu/master.m3u8'});
  assert.deepEqual(probe.videoOptions.map((o) => o.value), [0, 720]);
  assert.equal(fetchImpl.of('POST', '/api/media/probe')[0].body.page_url, TAB.url);

  const reply = await message({
    type: 'mt:download',
    url: 'https://cdn.example.edu/master.m3u8',
    mode: 'media',
    media: {kind: 'video', video_format: 'mkv', video_height: 720},
  });
  assert.equal(reply.ok, true);
  const [post] = fetchImpl.of('POST', '/api/downloads');
  assert.equal(post.body.mode, 'media');
  assert.equal(post.body.source, 'extension');
  assert.deepEqual(post.body.media, {kind: 'video', audio_format: 'auto', video_format: 'mkv', video_height: 720, format_id: ''});
});

test('content messages are validated', async () => {
  const {message} = setup();
  assert.match((await message({type: 'mt:transcribe', url: 'blob:https://a/1'})).error, /HTTP/);
  assert.match((await message({type: 'mt:nope', url: 'https://a.com/x'})).error, /Bilinmeyen/);
  assert.equal(await message({type: 'mt:transcribe', url: 'https://a.com/x'}, {id: 'someone-else', tab: TAB}), undefined);
  assert.match(
    (await message({type: 'mt:overlay-info'}, sender({tab: {id: 3, url: 'chrome://settings'}, url: 'chrome://settings'}))).error,
    /kullanılamaz/,
  );
});

test('webRequest media responses become per-tab source candidates', async () => {
  const {bg, message} = setup();
  await bg.onHeadersReceived({
    tabId: 3,
    statusCode: 200,
    url: 'https://cdn.example.edu/hls/master.m3u8',
    responseHeaders: [{name: 'Content-Type', value: 'application/vnd.apple.mpegurl'}],
  });
  await bg.onHeadersReceived({
    tabId: 3,
    statusCode: 200,
    url: 'https://cdn.example.edu/hls/seg1.ts',
    responseHeaders: [{name: 'content-type', value: 'video/mp2t'}],
  });
  await bg.onHeadersReceived({tabId: -1, statusCode: 200, url: 'https://x.com/a.mp4', responseHeaders: []});
  const reply = await message({type: 'mt:sources', dom: [{url: 'https://cdn.example.edu/l5.mp4'}], perf: []});
  assert.deepEqual(
    reply.candidates.map((c) => c.url),
    ['https://cdn.example.edu/l5.mp4', 'https://cdn.example.edu/hls/master.m3u8', TAB.url],
  );
});

test('Alt+click skip message makes the next capture leave the download to the browser', async () => {
  const {chrome, fetchImpl, bg, message} = setup();
  await message({type: 'mt:skip-capture', url: 'https://files.example.com/a.zip'});
  const outcome = await bg.capture.onCreated({
    id: 1,
    url: 'https://files.example.com/a.zip',
    totalBytes: 10 * 1024 * 1024,
    state: 'in_progress',
  });
  assert.equal(outcome.reason, 'skipped');
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
  assert.equal(chrome.callsOf('downloads.pause').length, 0);
});

test('context menus are created on install with Turkish titles', async () => {
  const {chrome} = setup();
  chrome.runtime.onInstalled.dispatch({reason: 'install'});
  await new Promise((resolve) => setImmediate(resolve));
  const created = chrome.callsOf('contextMenus.create').map((call) => call.args[0]);
  assert.equal(created.length, MENU_ITEMS.length);
  assert.ok(created.some((item) => item.title === 'MultiTool ile indir' && item.contexts.includes('link')));
  assert.ok(created.some((item) => item.title === 'MultiTool ile yazıya dönüştür' && item.contexts.includes('video')));
});

test('menu "MultiTool ile indir" on a link creates an extension download + notification', async () => {
  const {chrome, fetchImpl, bg} = setup();
  await bg.onMenuClicked({menuItemId: MENU_IDS.download, linkUrl: 'https://files.example.com/a.zip', pageUrl: TAB.url}, TAB);
  const [post] = fetchImpl.of('POST', '/api/downloads');
  assert.equal(post.body.url, 'https://files.example.com/a.zip');
  assert.equal(post.body.mode, 'auto');
  assert.equal(post.body.source, 'extension');
  assert.match(chrome.callsOf('notifications.create')[0].args[1].message, /MultiTool'a eklendi/);
});

test('menu transcribe on a YouTube page sends the page URL', async () => {
  const {fetchImpl, bg} = setup();
  const tab = {id: 9, url: 'https://www.youtube.com/watch?v=abc', title: 'Video'};
  await bg.onMenuClicked(
    {menuItemId: MENU_IDS.transcribe, srcUrl: 'blob:https://www.youtube.com/1', pageUrl: tab.url},
    tab,
  );
  const [post] = fetchImpl.of('POST', '/api/transcribe');
  assert.equal(post.body.url, 'https://www.youtube.com/watch?v=abc');
  assert.ok(!('model' in post.body));
});

test('menu failure shows a notification instead of throwing', async () => {
  const {chrome, bg} = setup({'POST /api/downloads': () => ({status: 500, json: {detail: 'Disk dolu'}})});
  await bg.onMenuClicked({menuItemId: MENU_IDS.download, linkUrl: 'https://a.com/f.zip', pageUrl: TAB.url}, TAB);
  assert.equal(chrome.callsOf('notifications.create')[0].args[1].message, 'Disk dolu');
});

/* ------------------------------- v3.1 ------------------------------- */

test('probe reply carries 8K-aware labels and the single audio label', async () => {
  const {message} = setup({
    'POST /api/media/probe': () => ({
      json: {
        title: 'Ders',
        direct: false,
        video: [
          {id: '1', height: 2160, fps: 60, filesize: 0},
          {id: '2', height: 1080, fps: 30, filesize: 0},
        ],
        audio: [{id: 'a', abr: 160, filesize: 0}],
      },
    }),
  });
  const probe = await message({type: 'mt:probe', url: 'https://cdn.example.edu/master.m3u8'});
  assert.deepEqual(
    probe.videoOptions.map((o) => o.label),
    ['En iyi (2160p60 · 4K)', '2160p60 · 4K', '1080p · Full HD'],
  );
  assert.equal(probe.audioLabel, 'En iyi ses · özgün kalite');
  assert.ok(!('audioOptions' in probe));
});

test('overlay audio download sends no format/quality choice', async () => {
  const {fetchImpl, message} = setup();
  await message({
    type: 'mt:download',
    url: 'https://www.youtube.com/watch?v=abc',
    mode: 'media',
    media: {kind: 'audio', audio_format: 'auto', format_id: ''},
  });
  const [post] = fetchImpl.of('POST', '/api/downloads');
  assert.deepEqual(post.body.media, {kind: 'audio', audio_format: 'auto', video_format: 'auto', video_height: 0, format_id: ''});
});

test('overlay download reports duplicate: true', async () => {
  const {message} = setup({
    'POST /api/downloads': (body) => ({status: 200, json: {id: 'd0', filename: 'l5.mp4', url: body.url, duplicate: true}}),
  });
  const reply = await message({type: 'mt:download', url: 'https://cdn.example.edu/l5.mp4', mode: 'file'});
  assert.equal(reply.ok, true);
  assert.equal(reply.duplicate, true);
});

test('menu download duplicate → "Bu dosya zaten indiriliyor" notification', async () => {
  const {chrome, bg} = setup({
    'POST /api/downloads': (body) => ({status: 200, json: {id: 'd0', filename: 'a.zip', url: body.url, duplicate: true}}),
  });
  await bg.onMenuClicked({menuItemId: MENU_IDS.download, linkUrl: 'https://files.example.com/a.zip', pageUrl: TAB.url}, TAB);
  assert.equal(chrome.callsOf('notifications.create')[0].args[1].message, 'Bu dosya zaten indiriliyor: a.zip');
});

test('page menu "Sayfadaki tüm bağlantıları indir" opens the grabber', async () => {
  const {chrome, bg} = setup();
  const item = MENU_ITEMS.find((entry) => entry.id === MENU_IDS.grabLinks);
  assert.equal(item.title, 'Sayfadaki tüm bağlantıları indir');
  assert.deepEqual(item.contexts, ['page']);
  chrome.scripting.frames = [{frameId: 0, result: {pageUrl: TAB.url, links: [{url: 'https://cdn.example.edu/l5.mp4', tag: 'a'}]}}];
  const result = await bg.onMenuClicked({menuItemId: MENU_IDS.grabLinks, pageUrl: TAB.url}, TAB);
  assert.equal(result.count, 1);
  assert.equal(chrome.callsOf('windows.create').length, 1);
  assert.equal(chrome.callsOf('notifications.create').length, 0);
});

test('grabber failure on a page shows a notification', async () => {
  const {chrome, bg} = setup();
  chrome.scripting.frames = new Error('Cannot access');
  assert.equal(await bg.onMenuClicked({menuItemId: MENU_IDS.grabLinks, pageUrl: TAB.url}, TAB), null);
  assert.match(chrome.callsOf('notifications.create')[0].args[1].message, /okunamadı/);
});

test('popup "Sayfadaki bağlantılar" message collects the given tab', async () => {
  const {chrome, message} = setup();
  chrome.scripting.frames = [{frameId: 0, result: {pageUrl: TAB.url, links: []}}];
  const popup = {id: chrome.runtime.id, url: 'chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk/popup.html'};
  const reply = await message({type: 'mt:grab-links', tabId: 3}, popup);
  assert.equal(reply.ok, true);
  assert.equal(reply.count, 0);
  assert.equal(chrome.callsOf('scripting.executeScript')[0].args[0].target.tabId, 3);
  assert.match((await message({type: 'mt:grab-links'}, popup)).error, /Sekme/);
  // An extension page shown in a tab is still an extension page, not a content script.
  const inTab = {...popup, tab: {id: 77, url: 'chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk/grabber.html'}};
  assert.equal((await message({type: 'mt:settings-changed'}, inTab)).ok, true);
});

/* ------------------- v3.1: wiring through the listeners ------------------- */

const MB = 1024 * 1024;

/** Lets queued listener work (fire-and-forget promises) finish. */
async function until(condition, rounds = 200) {
  for (let index = 0; index < rounds; index += 1) {
    if (condition()) return;
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert.fail('condition not reached');
}

const browserItem = (overrides = {}) => ({
  id: 71,
  url: 'https://dl2.files.example.com/get/Ubuntu-24.04.iso?expires=2',
  finalUrl: 'https://dl2.files.example.com/get/Ubuntu-24.04.iso?expires=2',
  referrer: 'https://files.example.com/ubuntu',
  filename: '',
  mime: 'application/octet-stream',
  totalBytes: 600 * MB,
  state: 'in_progress',
  ...overrides,
});

test('menu registration: removeAll first, every item (grabber included) maps to an action', async () => {
  const {chrome} = setup();
  chrome.runtime.onInstalled.dispatch({reason: 'update'});
  await until(() => chrome.callsOf('contextMenus.create').length === MENU_ITEMS.length);
  const names = chrome.calls.map((call) => call.name).filter((name) => name.startsWith('contextMenus.'));
  assert.equal(names[0], 'contextMenus.removeAll');
  const created = chrome.callsOf('contextMenus.create').map((call) => call.args[0]);
  assert.deepEqual(created.map((item) => item.id).sort(), Object.values(MENU_IDS).sort());
  assert.equal(new Set(created.map((item) => item.id)).size, created.length, 'ids are unique');
  const grab = created.find((item) => item.id === MENU_IDS.grabLinks);
  assert.equal(grab.title, 'Sayfadaki tüm bağlantıları indir');
  assert.deepEqual(grab.contexts, ['page']);
  assert.deepEqual(grab.documentUrlPatterns, ['http://*/*', 'https://*/*']);
  const actions = Object.fromEntries(created.map((item) => [item.id, menuAction(item.id)]));
  assert.deepEqual(actions, {
    [MENU_IDS.download]: 'download',
    [MENU_IDS.transcribe]: 'transcribe',
    [MENU_IDS.downloadPage]: 'download',
    [MENU_IDS.transcribePage]: 'transcribe',
    [MENU_IDS.grabLinks]: 'grab',
  });
  assert.equal(await setup().bg.onMenuClicked({menuItemId: 'unknown'}, TAB), null);
});

test('downloads.onCreated: a failed record with the same file → POST /refresh, no new record', async () => {
  const failed = {
    id: 'old',
    url: 'https://dl1.files.example.com/get/Ubuntu-24.04.iso?expires=1',
    filename: 'Ubuntu-24.04.iso',
    kind: 'file',
    status: 'failed',
    total_bytes: 600 * MB,
  };
  const {chrome, fetchImpl} = setup({
    'GET /api/downloads': () => ({json: [{...failed, id: 'done', status: 'completed'}, failed]}),
    'POST /api/downloads/old/refresh': (body) => ({json: {...failed, status: 'downloading', url: body.url}}),
  });
  chrome.downloads.onCreated.dispatch(browserItem());
  await until(() => chrome.callsOf('notifications.create').length === 1);
  const [refresh] = fetchImpl.of('POST', '/api/downloads/old/refresh');
  assert.equal(refresh.body.url, browserItem().finalUrl);
  assert.equal(refresh.body.headers.referer, 'https://files.example.com/ubuntu');
  assert.equal(refresh.body.headers.user_agent, 'UA/1');
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
  assert.equal(chrome.callsOf('downloads.cancel').length, 1);
  assert.equal(chrome.callsOf('downloads.erase').length, 1);
  assert.equal(chrome.callsOf('downloads.resume').length, 0);
  assert.match(chrome.callsOf('notifications.create')[0].args[1].message, /^Adres yenilendi/);
  // The same browser download id is never handled twice.
  chrome.downloads.onCreated.dispatch(browserItem());
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(fetchImpl.of('POST', '/api/downloads/old/refresh').length, 1);
});

test('downloads.onCreated: a paused record matched by size on the same site is refreshed too', async () => {
  const paused = {
    id: 'p1',
    url: 'https://dl1.files.example.com/get/token123',
    filename: 'download.bin',
    kind: 'file',
    status: 'paused',
    total_bytes: 600 * MB,
  };
  const {chrome, fetchImpl} = setup({
    'GET /api/downloads': () => ({json: [paused]}),
    'POST /api/downloads/p1/refresh': (body) => ({json: {...paused, status: 'downloading', url: body.url}}),
  });
  chrome.downloads.onCreated.dispatch(browserItem({id: 72}));
  await until(() => chrome.callsOf('notifications.create').length === 1);
  assert.equal(fetchImpl.of('POST', '/api/downloads/p1/refresh').length, 1);
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0);
});

test('downloads.onCreated: duplicate: true → "Bu dosya zaten indiriliyor"; clicking it opens the app', async () => {
  const {chrome, fetchImpl} = setup({
    'GET /api/downloads': () => ({json: []}),
    'POST /api/downloads': (body) => ({
      status: 200,
      json: {id: 'run', filename: 'Ubuntu-24.04.iso', url: body.url, status: 'downloading', duplicate: true},
    }),
    'POST /api/app/open': () => ({json: {ok: true}}),
  });
  chrome.downloads.onCreated.dispatch(browserItem({id: 73}));
  await until(() => chrome.callsOf('notifications.create').length === 1);
  const [id, options] = chrome.callsOf('notifications.create')[0].args;
  assert.equal(options.message, 'Bu dosya zaten indiriliyor: Ubuntu-24.04.iso');
  assert.equal(fetchImpl.of('POST', '/api/downloads')[0].body.source, 'capture');
  assert.equal(chrome.callsOf('downloads.cancel').length, 1, 'browser copy dropped, no second file');
  assert.equal(chrome.callsOf('downloads.resume').length, 0);

  chrome.notifications.onClicked.dispatch(id);
  await until(() => fetchImpl.of('POST', '/api/app/open').length === 1);
  assert.deepEqual(fetchImpl.of('POST', '/api/app/open')[0].body, {view: 'downloads'});
});

test('menu duplicate notification is clickable; plain info notifications are only cleared', async () => {
  const {chrome, fetchImpl, bg} = setup({
    'POST /api/downloads': (body) => ({status: 200, json: {id: 'd0', filename: 'a.zip', url: body.url, duplicate: true}}),
    'POST /api/app/open': () => ({json: {ok: true}}),
  });
  await bg.onMenuClicked({menuItemId: MENU_IDS.download, linkUrl: 'https://files.example.com/a.zip', pageUrl: TAB.url}, TAB);
  const [clickable] = chrome.callsOf('notifications.create')[0].args;
  chrome.notifications.onClicked.dispatch(clickable);
  await until(() => fetchImpl.of('POST', '/api/app/open').length === 1);

  await bg.onMenuClicked({menuItemId: MENU_IDS.download, pageUrl: 'chrome://newtab'}, {id: 5, url: 'chrome://newtab'});
  const [info, options] = chrome.callsOf('notifications.create')[1].args;
  assert.match(options.message, /adres bulunamadı/);
  chrome.notifications.onClicked.dispatch(info);
  await until(() => chrome.callsOf('notifications.clear').some((call) => call.args[0] === info));
  assert.equal(fetchImpl.of('POST', '/api/app/open').length, 1, 'info notifications do not open the app');
});

test('bulk: grabber list from the menu → POST /api/downloads/bulk ("Kuyruğa ekle" / "Hemen başlat")', async () => {
  const bulkReplies = [];
  const {chrome, fetchImpl, bg} = setup({
    'POST /api/downloads/bulk': (body) => {
      const reply = {created: body.items.slice(1).map((item, index) => ({id: `b${index}`, url: item.url})), duplicates: 1};
      bulkReplies.push(reply);
      return {json: reply};
    },
  });
  chrome.scripting.frames = [
    {
      frameId: 0,
      result: {
        pageUrl: TAB.url,
        links: [
          {url: 'https://cdn.example.edu/l5.mp4', tag: 'a', text: 'Video'},
          {url: 'https://cdn.example.edu/notlar.pdf', tag: 'a', text: 'Notlar'},
          {url: 'https://cdn.example.edu/kod.zip', tag: 'a', download: 'kod.zip'},
          {url: 'https://lms.example.edu/hakkinda', tag: 'a'},
        ],
      },
    },
  ];
  const opened = await bg.onMenuClicked({menuItemId: MENU_IDS.grabLinks, pageUrl: TAB.url}, TAB);
  assert.equal(opened.count, 4);
  assert.match(chrome.callsOf('windows.create')[0].args[0].url, /^chrome-extension:\/\/[a-z]+\/grabber\.html\?id=/);

  const grab = await loadGrab(chrome, opened.id);
  assert.deepEqual(
    groupLinks(grab.links).map((group) => group.label),
    ['Video', 'Belge', 'Arşiv', 'Diğer'],
  );
  const files = grab.links.filter((link) => link.category !== 'other');
  const api = createApi({chrome, fetchImpl, sleep: noSleep});

  const queued = await submitLinks({chrome, api, links: files, start: false, userAgent: 'UA/1'});
  const [first] = fetchImpl.of('POST', '/api/downloads/bulk');
  assert.equal(first.body.start, false);
  assert.equal(first.body.mode, 'auto');
  assert.equal(first.body.source, 'extension');
  assert.deepEqual(first.body.items.map((item) => item.url), files.map((link) => link.url));
  assert.deepEqual(first.body.items[0].headers, {cookie: 'sid=1', user_agent: 'UA/1', referer: TAB.url});
  assert.equal(first.body.items[0].page_url, TAB.url);
  assert.equal(first.body.items[2].filename, 'kod.zip');
  assert.deepEqual(queued, {created: 2, duplicates: 1});
  assert.equal(bulkResultText(queued, false), '2 indirme kuyruğa eklendi · 1 zaten indiriliyordu');

  const started = await submitLinks({chrome, api, links: files.slice(0, 1), start: true, userAgent: 'UA/1'});
  assert.equal(fetchImpl.of('POST', '/api/downloads/bulk')[1].body.start, true);
  assert.equal(bulkResultText(started, true), '1 zaten indiriliyordu');
  assert.equal(fetchImpl.of('POST', '/api/downloads').length, 0, 'bulk never falls back to single creates');
  assert.equal(bulkReplies.length, 2);
});

test('transcribe from the overlay and both menus never chooses a model (last-chosen settings apply)', async () => {
  const {fetchImpl, bg, message} = setup();
  await message({type: 'mt:transcribe', url: 'https://cdn.example.edu/l5.mp4'});
  await bg.onMenuClicked({menuItemId: MENU_IDS.transcribe, linkUrl: 'https://cdn.example.edu/l6.mp4', pageUrl: TAB.url}, TAB);
  await bg.onMenuClicked({menuItemId: MENU_IDS.transcribePage, pageUrl: 'https://www.youtube.com/watch?v=x'}, {
    id: 9,
    url: 'https://www.youtube.com/watch?v=x',
  });
  const posts = fetchImpl.of('POST', '/api/transcribe');
  assert.equal(posts.length, 3);
  for (const post of posts) {
    for (const key of ['model', 'language', 'options', 'transcription_profile', 'hotwords']) {
      assert.ok(!(key in post.body), key);
    }
  }
});
