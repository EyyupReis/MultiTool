import assert from 'node:assert/strict';
import {test} from 'node:test';

import {createApi} from '../api.js';
import {hostFamily, sameHostFamily} from '../core.js';
import {
  GRAB_KEY_PREFIX,
  buildBulkBodies,
  bulkResultText,
  filterLinks,
  groupLinks,
  linkCategory,
  loadGrab,
  mergeFrameLinks,
  openGrabber,
  parseExtensions,
  submitLinks,
} from '../grab.js';
import {createFakeChrome, createFakeFetch, noSleep} from './fake-chrome.js';

const PAGE = 'https://www.example.com/files/';

const frames = [
  {
    frameId: 0,
    result: {
      pageUrl: PAGE,
      title: 'Dosyalar',
      links: [
        {url: 'https://www.example.com/a/movie.MP4', tag: 'a', text: 'Film'},
        {url: 'https://www.example.com/a/movie.MP4#t=10', tag: 'a', text: 'Film (dup)'},
        {url: 'https://cdn.example.com/b/song.flac', tag: 'a', text: 'Şarkı'},
        {url: 'https://dl.other.org/setup.exe', tag: 'a', text: 'Kurulum', download: 'kurulum.exe'},
        {url: 'https://www.example.com/docs/rapor%202024.pdf', tag: 'a', text: 'Rapor'},
        {url: 'https://www.example.com/pack.tar.gz', tag: 'a'},
        {url: 'https://www.example.com/img/cat', tag: 'img', text: 'kedi'},
        {url: 'https://www.example.com/about', tag: 'a', text: 'Hakkında'},
        {url: 'javascript:void(0)', tag: 'a'},
      ],
    },
  },
  {
    frameId: 3,
    result: {
      pageUrl: 'https://player.example.net/embed/1',
      links: [
        {url: 'https://media.example.net/live/master.m3u8', tag: 'video'},
        {url: 'https://cdn.example.com/b/song.flac', tag: 'a'},
      ],
    },
  },
  {frameId: 4, result: null},
];

test('link classification by extension (same categories as the app)', () => {
  assert.equal(linkCategory('https://a.com/x.mkv'), 'video');
  assert.equal(linkCategory('https://a.com/x.m3u8?sig=1'), 'video');
  assert.equal(linkCategory('https://a.com/x.opus'), 'audio');
  assert.equal(linkCategory('https://a.com/x.docx'), 'document');
  assert.equal(linkCategory('https://a.com/x.7z'), 'archive');
  assert.equal(linkCategory('https://a.com/x.iso'), 'archive');
  assert.equal(linkCategory('https://a.com/x.AppImage'), 'program');
  assert.equal(linkCategory('https://a.com/x.webp'), 'image');
  assert.equal(linkCategory('https://a.com/photo', 'img'), 'image');
  assert.equal(linkCategory('https://a.com/page.html'), 'other');
  assert.equal(linkCategory('https://a.com/'), 'other');
});

test('frames are merged, de-duplicated (fragment ignored) and keep their page as referer', () => {
  const links = mergeFrameLinks(frames, {fallbackPage: PAGE});
  assert.equal(links.length, 8);
  const movie = links.find((link) => link.url.endsWith('movie.MP4'));
  assert.equal(movie.category, 'video');
  assert.equal(movie.extension, 'mp4');
  assert.equal(movie.page, PAGE);
  const stream = links.find((link) => link.url.endsWith('master.m3u8'));
  assert.equal(stream.page, 'https://player.example.net/embed/1');
  assert.ok(!links.some((link) => link.url.startsWith('javascript:')));
  assert.equal(links.filter((link) => link.url.endsWith('song.flac')).length, 1);
});

test('groups come in the fixed Turkish order', () => {
  const groups = groupLinks(mergeFrameLinks(frames));
  assert.deepEqual(
    groups.map((group) => group.label),
    ['Video', 'Ses', 'Belge', 'Arşiv', 'Program', 'Resim', 'Diğer'],
  );
  assert.deepEqual(groups[0].links.map((link) => link.extension), ['mp4', 'm3u8']);
});

test('filters: extensions, search (decoded, Turkish case) and "only this domain"', () => {
  const links = mergeFrameLinks(frames);
  assert.deepEqual([...parseExtensions('mp4, .ZIP *.pdf;flac')], ['mp4', 'zip', 'pdf', 'flac']);
  assert.deepEqual(
    filterLinks(links, {extensions: 'mp4 pdf'}).map((link) => link.extension),
    ['mp4', 'pdf'],
  );
  assert.deepEqual(filterLinks(links, {search: 'RAPOR 2024'}).map((link) => link.extension), ['pdf']);
  assert.deepEqual(filterLinks(links, {search: 'şarkı'}).map((link) => link.extension), ['flac']);
  const same = filterLinks(links, {sameDomain: true, pageUrl: PAGE});
  assert.ok(same.every((link) => hostFamily(link.url) === 'example.com'));
  assert.ok(same.some((link) => link.url.startsWith('https://cdn.example.com/')), 'subdomains count as the same site');
  assert.ok(!same.some((link) => link.url.includes('other.org') || link.url.includes('example.net')));
  assert.equal(sameHostFamily('https://a.b.uni.edu.tr/x', 'https://uni.edu.tr/'), true);
  assert.equal(sameHostFamily('https://x.com/', 'https://y.com/'), false);
});

test('bulk payload: per-item cookies (read once per host), UA, referer, page_url, filename', async () => {
  const chrome = createFakeChrome({
    cookies: ({url}) => [{name: 'host', value: new URL(url).host}],
  });
  const links = mergeFrameLinks(frames).filter((link) => link.category !== 'other');
  const extra = {url: 'https://www.example.com/a/second.mp4', page: PAGE, download: ''};
  const [body, ...rest] = await buildBulkBodies({chrome, links: [...links, extra], start: false, userAgent: 'UA/2'});
  assert.equal(rest.length, 0);
  assert.equal(body.start, false);
  assert.equal(body.mode, 'auto');
  assert.equal(body.source, 'extension');
  const movie = body.items.find((item) => item.url.endsWith('movie.MP4'));
  assert.deepEqual(movie, {
    url: 'https://www.example.com/a/movie.MP4',
    page_url: PAGE,
    headers: {cookie: 'host=www.example.com', user_agent: 'UA/2', referer: PAGE},
  });
  const setup = body.items.find((item) => item.url.endsWith('setup.exe'));
  assert.equal(setup.filename, 'kurulum.exe');
  assert.equal(setup.headers.cookie, 'host=dl.other.org');
  const stream = body.items.find((item) => item.url.endsWith('master.m3u8'));
  assert.equal(stream.headers.referer, 'https://player.example.net/embed/1');
  const hosts = chrome.callsOf('cookies.getAll').map((call) => new URL(call.args[0].url).host);
  assert.equal(new Set(hosts).size, hosts.length, 'cookies read once per host');
});

test('bulk payload is split into chunks of 500 and results are summed', async () => {
  const chrome = createFakeChrome();
  const links = Array.from({length: 1201}, (_, index) => ({url: `https://a.com/f${index}.zip`, page: PAGE}));
  const bodies = await buildBulkBodies({chrome, links});
  assert.deepEqual(bodies.map((body) => body.items.length), [500, 500, 201]);

  const fetchImpl = createFakeFetch({
    'POST /api/downloads/bulk': (body) => ({
      json: {created: body.items.slice(0, body.items.length - 2).map((item) => ({url: item.url})), duplicates: 2},
    }),
  });
  const api = createApi({chrome, fetchImpl, sleep: noSleep});
  const outcome = await submitLinks({chrome, api, links, start: true, userAgent: 'UA'});
  assert.deepEqual(outcome, {created: 1195, duplicates: 6});
  assert.equal(fetchImpl.of('POST', '/api/downloads/bulk').length, 3);
  assert.equal(bulkResultText(outcome, true), '1195 indirme başlatıldı · 6 zaten indiriliyordu');
  assert.equal(bulkResultText({created: 2, duplicates: 0}, false), '2 indirme kuyruğa eklendi');
  assert.equal(bulkResultText({created: 0, duplicates: 0}), 'Yeni indirme eklenmedi.');
});

test('openGrabber collects all frames, stores the list and opens a 900×640 window', async () => {
  const tab = {id: 5, url: PAGE, title: 'Dosyalar'};
  const chrome = createFakeChrome({frames, tabs: {5: tab}});
  const result = await openGrabber(chrome, tab, {now: () => 1000});
  assert.equal(result.count, 8);
  const [injection] = chrome.callsOf('scripting.executeScript').map((call) => call.args[0]);
  assert.deepEqual(injection.target, {tabId: 5, allFrames: true});
  assert.equal(typeof injection.func, 'function');
  const [win] = chrome.callsOf('windows.create').map((call) => call.args[0]);
  assert.equal(win.type, 'popup');
  assert.equal(win.width, 900);
  assert.equal(win.height, 640);
  assert.match(win.url, /^chrome-extension:\/\/lebhcafakliahpambbkdkdeocmjiehlk\/grabber\.html\?id=/);
  const stored = await loadGrab(chrome, result.id);
  assert.equal(stored.pageUrl, PAGE);
  assert.equal(stored.links.length, 8);
  assert.equal(await loadGrab(chrome, 'missing'), null);
});

test('openGrabber keeps only the last three lists and falls back to a tab', async () => {
  const tab = {id: 5, url: PAGE, title: ''};
  const chrome = createFakeChrome({frames});
  chrome.windows.create = async () => {
    throw new Error('no windows');
  };
  let clock = 0;
  for (let index = 0; index < 5; index += 1) await openGrabber(chrome, tab, {now: () => (clock += 1)});
  const keys = Object.keys(chrome.storage.session.data).filter((key) => key.startsWith(GRAB_KEY_PREFIX));
  assert.equal(keys.length, 3);
  assert.equal(chrome.callsOf('tabs.create').length, 5);
});

test('openGrabber refuses non-http tabs and unreadable pages', async () => {
  const chrome = createFakeChrome({frames: new Error('Cannot access contents of the page')});
  await assert.rejects(openGrabber(chrome, {id: 1, url: 'chrome://settings'}), /toplanamaz/);
  await assert.rejects(openGrabber(chrome, {id: 1, url: PAGE}), /okunamadı/);
});
