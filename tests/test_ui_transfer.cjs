'use strict';
// DOM-free checks for the MultiTool 3 UI's pure ES modules (formatting, segment bar math,
// filters, probe quality lists, row actions/badges, stats, batch/import, scheduler, routing,
// settings payload + debounce, extension setup helpers). No browser, network,
// app data or third-party dependencies. Run: node tests/test_ui_transfer.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const STATIC = path.join(__dirname, '..', 'static', 'js');
const load = rel => import(pathToFileURL(path.join(STATIC, rel)).href);
const MB = 1024 * 1024;

test('byte and speed formatting (tr-TR, binary units)', async () => {
  const { formatBytes, formatSpeed } = await load('format.js');
  assert.equal(formatBytes(null), '—');
  assert.equal(formatBytes(undefined, 'Bilinmiyor'), 'Bilinmiyor');
  assert.equal(formatBytes(Infinity), '—');
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(0.5), '1 B');
  assert.equal(formatBytes(1536), '1,5 KB');
  assert.equal(formatBytes(1024 ** 3), '1 GB');
  assert.equal(formatBytes(1840 * MB), '1,8 GB');
  assert.equal(formatSpeed(12.4 * MB), '12,4 MB/sn');
  assert.equal(formatSpeed(null), '—');
  assert.equal(formatSpeed(-1), '—');
  assert.equal(formatSpeed(0), '0 B/sn');
});

test('ETA, clock, duration and percent formatting', async () => {
  const { formatEta, formatClock, formatDuration, formatPercent, formatDate } = await load('format.js');
  assert.equal(formatEta(null), '—');
  assert.equal(formatEta(NaN, 'Hesaplanıyor'), 'Hesaplanıyor');
  assert.equal(formatEta(0), 'Bitiyor');
  assert.equal(formatEta(44.2), '45 sn');
  assert.equal(formatEta(125), '2 dk 5 sn');
  assert.equal(formatEta(180), '3 dk');
  assert.equal(formatEta(3600 + 240), '1 sa 4 dk');
  assert.equal(formatEta(40 * 24 * 3600), '—');
  assert.equal(formatClock(65), '01:05');
  assert.equal(formatClock(3725), '1:02:05');
  assert.equal(formatClock(-3), '00:00');
  assert.equal(formatDuration(3120), '52 dk');
  assert.equal(formatDuration(3720), '1 sa 2 dk');
  assert.equal(formatDuration(0), '');
  assert.equal(formatPercent(37.46), '%37,5');
  assert.equal(formatPercent(100), '%100');
  assert.equal(formatPercent(140), '%100');
  assert.equal(formatPercent(null), '—');
  assert.equal(formatDate('not a date'), '');
  assert.match(formatDate('2026-11-25T10:00:00Z', new Date('2026-12-01')), /25 Kas/);
});

test('segment layout maps byte ranges to percentages', async () => {
  const { segmentLayout } = await load('logic/downloads.js');
  const layout = segmentLayout([
    { start: 500, end: 999, done: 250 },
    { start: 0, end: 499, done: 500 },
  ], 1000);
  assert.equal(layout.length, 2);
  assert.deepEqual(layout[0], { left: 0, width: 50, done: 1 });   // sorted by start
  assert.deepEqual(layout[1], { left: 50, width: 50, done: 0.5 });
  assert.deepEqual(segmentLayout([], 1000), []);
  assert.deepEqual(segmentLayout(null, 1000), []);
  // unknown total falls back to the last segment end; invalid rows are ignored; max 32
  const inferred = segmentLayout([{ start: 0, end: 99, done: 200 }, { start: 'x', end: 5 }], null);
  assert.deepEqual(inferred, [{ left: 0, width: 100, done: 1 }]);
  const many = Array.from({ length: 40 }, (_, i) => ({ start: i * 10, end: i * 10 + 9, done: 0 }));
  assert.equal(segmentLayout(many, 400).length, 32);
});

test('segment covers: remaining parts, gaps, dividers and fallbacks', async () => {
  const { segmentCovers } = await load('logic/downloads.js');
  const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, `${a} ≈ ${b}`);
  const result = segmentCovers({
    status: 'downloading', total_bytes: 1000,
    segments: [{ start: 0, end: 499, done: 250 }, { start: 500, end: 899, done: 400 }],
  });
  assert.equal(result.mode, 'segments');
  assert.deepEqual(result.dividers, [50]);
  assert.equal(result.covers.length, 2);
  close(result.covers[0].left, 25); close(result.covers[0].width, 25);  // first half of seg 1 done
  close(result.covers[1].left, 90); close(result.covers[1].width, 10);  // unassigned tail
  assert.deepEqual(segmentCovers({ status: 'completed', segments: [{ start: 0, end: 9, done: 0 }] }).covers, []);
  const single = segmentCovers({ status: 'downloading', total_bytes: 200, downloaded_bytes: 50, segments: [] });
  assert.equal(single.mode, 'single');
  assert.deepEqual(single.covers, [{ left: 25, width: 75 }]);
  assert.equal(segmentCovers({ status: 'downloading', total_bytes: null, downloaded_bytes: 9 }).mode, 'indeterminate');
});

test('progress, summary and polling interval', async () => {
  const { progressPercent, summarize, pollInterval } = await load('logic/downloads.js');
  assert.equal(progressPercent({ total_bytes: 400, downloaded_bytes: 100 }), 25);
  assert.equal(progressPercent({ total_bytes: null, downloaded_bytes: 100 }), null);
  assert.equal(progressPercent({ status: 'completed', total_bytes: null }), 100);
  const list = [
    { status: 'downloading', speed_bps: 100 },
    { status: 'merging', speed_bps: 5 },
    { status: 'queued', speed_bps: 999 },
    { status: 'paused', speed_bps: 50 },
    { status: 'completed' },
    { status: 'cancelled' },
  ];
  assert.deepEqual(summarize(list), { active: 3, speed: 105, finished: 2, total: 6 });
  assert.equal(pollInterval(list), 1000);
  assert.equal(pollInterval([{ status: 'paused' }, { status: 'completed' }]), 4000);
  assert.equal(pollInterval([]), 4000);
});

test('category, status and search filters', async () => {
  const { filterDownloads, countByCategory, categoryFromName, displayName, normalizeUrl } = await load('logic/downloads.js');
  const list = [
    { id: 1, status: 'downloading', category: 'video', filename: 'Ders Kaydı.mp4', url: 'https://a.test/x' },
    { id: 2, status: 'paused', category: 'audio', filename: 'podcast.mp3', url: 'https://b.test/p' },
    { id: 3, status: 'completed', category: 'document', filename: 'rapor.pdf', url: 'https://c.test/r' },
    { id: 4, status: 'failed', category: 'bogus', filename: '', url: 'https://d.test/dosya%20adi.bin' },
    { id: 5, status: 'cancelled', category: 'video', filename: 'iptal.mkv', url: 'https://e.test/i' },
  ];
  const ids = options => filterDownloads(list, options).map(item => item.id);
  assert.deepEqual(ids({}), [1, 2, 3, 4, 5]);
  assert.deepEqual(ids({ category: 'video' }), [1, 5]);
  assert.deepEqual(ids({ category: 'other' }), [4]);
  assert.deepEqual(ids({ status: 'active' }), [1, 2]);
  assert.deepEqual(ids({ status: 'completed' }), [3]);
  assert.deepEqual(ids({ status: 'failed' }), [4, 5]);
  assert.deepEqual(ids({ query: 'KAYDI' }), [1]);            // Turkish-aware, case-insensitive
  assert.deepEqual(ids({ query: 'b.test' }), [2]);           // matches URL too
  assert.deepEqual(ids({ category: 'video', status: 'failed', query: 'iptal' }), [5]);
  const counts = countByCategory(list);
  assert.equal(counts.all, 5);
  assert.equal(counts.video, 2);
  assert.equal(counts.other, 1);
  assert.equal(displayName(list[3]), 'dosya adi.bin');
  assert.equal(categoryFromName('Film.MKV'), 'video');
  assert.equal(categoryFromName('setup.AppImage'), 'program');
  assert.equal(categoryFromName('noext'), 'other');
  assert.equal(normalizeUrl(' https://x.test/a b '), 'https://x.test/a%20b');
  assert.equal(normalizeUrl('ftp://x.test'), null);
  assert.equal(normalizeUrl('https://user:pw@x.test'), null);
  assert.equal(normalizeUrl('nonsense'), null);
});

test('probe quality lists are best-first, deduplicated and labelled', async () => {
  const { videoQualityOptions, heightLabel, defaultQualityKey, codecName, bestAudio, bestAudioDetail } = await load('logic/downloads.js');
  const probe = {
    video: [
      { id: '136', height: 720, width: 1280, fps: 30, codec: 'avc1.4d401f', filesize: 300 * MB },
      { id: '299', height: 1080, width: 1920, fps: 60, codec: 'avc1.64002a', filesize: 900 * MB },
      { id: '137', height: 1080, width: 1920, fps: 30, codec: 'avc1.640028', filesize: 600 * MB },
      { id: '248', height: 1080, width: 1920, fps: 30, codec: 'vp9', filesize: null },
      { id: '571', height: 4320, width: 7680, fps: 30, codec: 'av01.0.16M.08', filesize: 1100 * MB },
      { id: '313', height: 2160, width: 3840, fps: 30, codec: 'vp9', filesize: 0 },
      { id: '271', height: 1440, width: 2560, fps: 30, codec: 'vp9' },
      { id: '135', height: 480, width: 854, fps: 30, codec: 'avc1' },
      { id: 'sb', height: 0, codec: 'none' },
      { id: 'huge', height: 9000, codec: 'vp9' },
    ],
    audio: [
      { id: '249', abr: 50, codec: 'opus', filesize: 19 * MB },
      { id: '251', abr: 160, codec: 'opus', filesize: 100 * MB },
      { id: '140', abr: 129.4, codec: 'mp4a.40.2', filesize: 49 * MB },
    ],
  };
  const video = videoQualityOptions(probe);
  assert.deepEqual(video.map(o => o.label), [
    'En iyi (4320p · 8K)', '4320p · 8K', '2160p · 4K', '1440p · 2K', '1080p60 · Full HD', '720p · HD', '480p',
  ]);
  assert.equal(video[0].key, 'best');
  assert.equal(video[0].height, 0, 'best → video_height 0');
  assert.equal(video[0].size, video[1].size);
  assert.equal(video[1].size, '~1,2 GB');                  // 1100 MB video + 100 MB best audio
  assert.equal(video[2].size, '', 'unknown / zero size shows nothing');
  const fullHd = video.find(o => o.height === 1080);
  assert.equal(fullHd.key, 'h:1080');
  assert.equal(fullHd.size, '~1000 MB');                   // largest 1080p stream (900) + audio (100)
  assert.equal(fullHd.detail, '1920×1080 · 60 fps · H.264, VP9');
  assert.ok(video.every(o => o.format_id === ''), 'server picks streams by height');
  assert.equal(new Set(video.map(o => o.key)).size, video.length, 'one row per height');

  assert.equal(heightLabel(1080, 60), '1080p60 · Full HD');
  assert.equal(heightLabel(1080, 30), '1080p · Full HD');
  assert.equal(heightLabel(720, 50), '720p50 · HD');
  assert.equal(heightLabel(360), '360p');
  assert.equal(heightLabel(0), '');

  const vertical = videoQualityOptions({ video: [{ height: 1920, width: 1080 }, { height: 1280, width: 720 }] });
  assert.deepEqual(vertical.slice(1).map(o => o.height), [1080, 720], 'vertical videos: the shorter side names the quality');
  assert.ok(vertical[1].detail.startsWith('1080×1920'));
  const empty = videoQualityOptions({});
  assert.deepEqual(empty.map(o => [o.key, o.label, o.height]), [['best', 'En iyi kalite', 0]]);

  assert.equal(defaultQualityKey(video, 1080), 'h:1080');
  assert.equal(defaultQualityKey(video, 900), 'h:720');    // nearest lower
  assert.equal(defaultQualityKey(video, 0), 'best');
  assert.equal(defaultQualityKey(video, 144), 'best');     // nothing low enough
  assert.equal(defaultQualityKey(empty, 1080), 'best');

  // Audio: no choice, just the best stream described.
  assert.equal(bestAudio(probe).id, '251');
  assert.equal(bestAudioDetail(probe), 'Opus · 160 kb/sn · ~100 MB');
  assert.equal(bestAudioDetail({ audio: [] }), '');
  assert.equal(codecName('av01.0.08M.08'), 'AV1');
  assert.equal(codecName('mp4a.40.2'), 'AAC');
  assert.equal(codecName('none'), '');
});

test('available row actions follow status and queue membership', async () => {
  const { availableActions, menuGroups } = await load('logic/downloads.js');
  assert.deepEqual(availableActions({ status: 'downloading' }),
    ['pause', 'window', 'rename', 'limit', 'copy', 'cancel', 'remove']);
  assert.deepEqual(availableActions({ status: 'paused', kind: 'file' }),
    ['resume', 'window', 'rename', 'folder', 'limit', 'refresh', 'copy', 'cancel', 'remove']);
  assert.deepEqual(availableActions({ status: 'paused', kind: 'media' }),
    ['resume', 'window', 'rename', 'folder', 'limit', 'copy', 'cancel', 'remove']);
  // v3.2: waiting for a folder → "choose folder" first, no second folder entry
  assert.deepEqual(availableActions({ status: 'paused', kind: 'file', awaiting_folder: true }),
    ['folder', 'resume', 'window', 'rename', 'limit', 'refresh', 'copy', 'cancel', 'remove']);
  assert.ok(availableActions({ status: 'queued', group: { id: 'g' } }).includes('list-cancel'));
  assert.ok(!availableActions({ status: 'queued' }).includes('list-cancel'));
  assert.deepEqual(availableActions({ status: 'completed' }),
    ['window', 'open', 'reveal', 'rename', 'checksum', 'copy', 'remove']);
  assert.deepEqual(availableActions({ status: 'failed' }),
    ['retry', 'window', 'rename', 'folder', 'refresh', 'copy', 'remove']);
  assert.deepEqual(availableActions({ status: 'cancelled' }), ['retry', 'rename', 'copy', 'remove']);
  assert.deepEqual(availableActions({ status: 'merging' }), ['window', 'copy', 'cancel', 'remove']);
  // queued records get the move group, as its own menu section
  const queued = menuGroups({ status: 'paused', in_queue: true, kind: 'file' });
  assert.deepEqual(queued[2], ['move-top', 'move-up', 'move-down', 'move-bottom']);
  assert.ok(!availableActions({ status: 'completed', in_queue: true }).includes('move-up'));
});

test('row details: queue badge, fragments, checksum and scan badges', async () => {
  const { queueBadge, statusLabel, fragmentText, recordBadges, compareChecksum, isQueued } = await load('logic/downloads.js');
  assert.equal(queueBadge({ status: 'paused', in_queue: true, queue_position: 3 }), 'Kuyrukta #3');
  assert.equal(queueBadge({ status: 'queued' }), 'Kuyrukta');
  assert.equal(queueBadge({ status: 'completed', in_queue: true, queue_position: 1 }), '');
  assert.equal(queueBadge({ status: 'downloading' }), '');
  assert.equal(statusLabel({ status: 'paused', in_queue: true }), 'Kuyrukta');
  assert.equal(statusLabel({ status: 'paused' }), 'Duraklatıldı');
  assert.equal(isQueued({ status: 'paused', in_queue: true }), true);

  assert.equal(fragmentText({ status: 'downloading', fragments: { done: 12, total: 340 } }), 'Parça 12/340');
  assert.equal(fragmentText({ status: 'downloading', fragments: { done: 999, total: 340 } }), 'Parça 340/340');
  assert.equal(fragmentText({ status: 'completed', fragments: { done: 340, total: 340 } }), '');
  assert.equal(fragmentText({ status: 'downloading', fragments: null }), '');

  const badges = rec => recordBadges(rec).map(b => [b.key, b.text, b.tone]);
  assert.deepEqual(badges({}), []);
  assert.deepEqual(badges({ checksum: { algo: 'sha256', status: 'running', value: null } }), [['checksum', 'SHA-256 hesaplanıyor…', 'muted']]);
  assert.deepEqual(badges({ checksum: { algo: 'md5', status: 'done', value: 'abc' }, scan: { status: 'clean', detail: '' } }),
    [['checksum', 'MD5 ✓', 'accent'], ['scan', 'Temiz', 'success']]);
  assert.deepEqual(badges({ scan: { status: 'infected', detail: 'Eicar' } }), [['scan', 'Virüs bulundu', 'danger']]);
  assert.match(recordBadges({ scan: { status: 'infected', detail: 'Eicar' } })[0].title, /Eicar/);
  assert.deepEqual(badges({ scan: { status: 'error' }, checksum: { algo: 'sha1', status: 'error' } }),
    [['checksum', 'SHA-1 hatası', 'danger'], ['scan', 'Taranamadı', 'warning']]);

  assert.equal(compareChecksum('', 'abc'), '');
  assert.equal(compareChecksum('  SHA256: AB CD ', 'abcd'), 'match');
  assert.equal(compareChecksum('ab:cd', 'abcd'), 'match');
  assert.equal(compareChecksum('abce', 'abcd'), 'mismatch');
});

test('stats line and panel rows from GET /api/stats', async () => {
  const { statsText, statsTitle, statsRows } = await load('logic/downloads.js');
  const stats = { today_bytes: 3.2 * 1024 ** 3, week_bytes: 10 * 1024 ** 3, total_bytes: 41 * 1024 ** 3, completed_count: 1234, average_speed_bps: 12.4 * MB };
  assert.equal(statsText(stats), 'Bugün 3,2 GB · Toplam 41 GB');
  assert.equal(statsText(null), '');
  assert.equal(statsText({}), '');
  assert.equal(statsTitle(stats), 'Bu hafta 10 GB · 1234 tamamlanan dosya · ortalama 12,4 MB/sn');
  assert.deepEqual(statsRows(stats).map(r => [r.key, r.value]), [
    ['today', '3,2 GB'], ['week', '10 GB'], ['total', '41 GB'], ['count', '1.234 dosya'], ['speed', '12,4 MB/sn'],
  ]);
  assert.deepEqual(statsRows({ today_bytes: 0 }).map(r => r.value), ['0 B', '—', '—', '—', '—']);
  assert.deepEqual(statsRows(undefined), []);
});

test('dropped / pasted text yields unique http(s) URLs', async () => {
  const { urlsFromText } = await load('logic/downloads.js');
  assert.deepEqual(urlsFromText('# comment\nhttps://a.test/x.zip\r\nhttps://a.test/x.zip\nftp://no.test\n<https://b.test/y.iso>, "https://c.test/z.mp4".'),
    ['https://a.test/x.zip', 'https://b.test/y.iso', 'https://c.test/z.mp4']);
  assert.deepEqual(urlsFromText('metin yok'), []);
  assert.deepEqual(urlsFromText(null), []);
  assert.equal(urlsFromText(Array.from({ length: 20 }, (_, i) => `https://a.test/${i}`).join(' '), 5).length, 5);
});

test('batch: pattern detection, checklist state, bulk items and result text', async () => {
  const { looksLikePattern, parseUrlList, selectionSummary, toggleAll, bulkItems, bulkResultText, BULK_LIMIT } = await load('logic/batch.js');
  assert.equal(looksLikePattern('https://x.test/img[001-120].jpg'), true);
  assert.equal(looksLikePattern('https://x.test/[a-z]/[1-3].png'), true);
  assert.equal(looksLikePattern('https://x.test/a.jpg\nhttps://x.test/[1-2].jpg'), false, 'multi-line is a list');
  assert.equal(looksLikePattern('https://x.test/plain.jpg'), false);
  assert.equal(looksLikePattern(''), false);
  assert.deepEqual(parseUrlList('https://a.test/1 https://a.test/2\nhttps://a.test/1'), ['https://a.test/1', 'https://a.test/2']);

  const urls = ['u1', 'u2', 'u3'];
  assert.deepEqual(selectionSummary(urls, new Set(urls)), { count: 3, total: 3, all: true, none: false, indeterminate: false, overLimit: false });
  assert.deepEqual(selectionSummary(urls, new Set(['u2'])), { count: 1, total: 3, all: false, none: false, indeterminate: true, overLimit: false });
  assert.equal(selectionSummary([], new Set()).all, false);
  assert.equal(selectionSummary(urls, new Set(urls), 2).overLimit, true);
  assert.deepEqual([...toggleAll(urls, new Set(['u1']))], urls);
  assert.deepEqual([...toggleAll(urls, new Set(urls))], []);
  assert.deepEqual(bulkItems(urls, new Set(['u3', 'u1'])), [{ url: 'u1' }, { url: 'u3' }], 'list order kept');
  assert.equal(bulkItems(Array.from({ length: 600 }, (_, i) => `u${i}`), new Set(Array.from({ length: 600 }, (_, i) => `u${i}`))).length, BULK_LIMIT);
  assert.equal(BULK_LIMIT, 500);

  assert.equal(bulkResultText({ created: [{}, {}], duplicates: 1 }), '2 indirme eklendi · 1 tanesi zaten listede.');
  assert.equal(bulkResultText({ created: [{}], duplicates: 0 }, false), '1 indirme kuyruğa eklendi.');
  assert.equal(bulkResultText({ created: [], duplicates: 3 }), 'Yeni indirme eklenmedi · 3 tanesi zaten listede.');
});

test('batch: list import never carries headers and skips bad rows', async () => {
  const { importItems, exportFileName } = await load('logic/batch.js');
  const exported = JSON.stringify([
    { url: 'https://a.test/1.zip', filename: ' bir.zip ', page_url: 'https://a.test/', headers: { Cookie: 'x' } },
    { url: 'https://a.test/1.zip' },
    { url: 'javascript:alert(1)' },
    'https://b.test/2.iso',
    42,
  ]);
  assert.deepEqual(importItems(exported), {
    items: [
      { url: 'https://a.test/1.zip', filename: 'bir.zip', page_url: 'https://a.test/' },
      { url: 'https://b.test/2.iso' },
    ],
    skipped: 3,
  });
  assert.deepEqual(importItems('{"items":[{"url":"https://c.test/x"}]}').items, [{ url: 'https://c.test/x' }]);
  assert.deepEqual(importItems('﻿https://d.test/a\nhttps://d.test/b\n').items, [{ url: 'https://d.test/a' }, { url: 'https://d.test/b' }]);
  assert.deepEqual(importItems('{"foo": 1}'), { items: [], skipped: 0 });
  assert.equal(exportFileName(new Date(2026, 10, 6)), 'multitool-indirmeler-2026-11-06.json');
});

test('scheduler: normalisation, validation and summaries', async () => {
  const { normalizeScheduler, schedulerError, schedulerSummary, daysSummary, afterDoneLabel, isValidTime, isPowerAction } = await load('logic/scheduler.js');
  assert.deepEqual(normalizeScheduler({ enabled: 1, start_time: '02:00', stop_time: '25:00', days: [6, '0', 0, 9, 2.5], after_done: 'reboot' }),
    { enabled: true, start_time: '02:00', stop_time: '', days: [0, 6], after_done: 'none' });
  assert.deepEqual(normalizeScheduler(), { enabled: false, start_time: '', stop_time: '', days: [], after_done: 'none' });
  assert.equal(isValidTime('23:59'), true);
  assert.equal(isValidTime('7:00'), false);
  assert.equal(schedulerError({ enabled: false, start_time: '', days: [] }), '');
  assert.match(schedulerError(normalizeScheduler({ enabled: true, days: [0] })), /Başlama saatini/);
  assert.match(schedulerError(normalizeScheduler({ enabled: true, start_time: '02:00', days: [] })), /En az bir gün/);
  assert.match(schedulerError(normalizeScheduler({ enabled: true, start_time: '02:00', stop_time: '02:00', days: [1] })), /farklı/);
  assert.equal(schedulerError(normalizeScheduler({ enabled: true, start_time: '02:00', stop_time: '08:00', days: [1] })), '');
  assert.equal(daysSummary([0, 1, 2, 3, 4, 5, 6]), 'Her gün');
  assert.equal(daysSummary([4, 3, 2, 1, 0]), 'Hafta içi');
  assert.equal(daysSummary([5, 6]), 'Hafta sonu');
  assert.equal(daysSummary([0, 2, 4]), 'Pzt, Çar, Cum');
  assert.equal(daysSummary([]), 'Gün seçilmedi');
  assert.equal(schedulerSummary({ enabled: false, start_time: '02:00' }), 'Kapalı');
  assert.equal(schedulerSummary({ enabled: true, start_time: '02:00', stop_time: '08:00', days: [0, 1, 2, 3, 4, 5, 6] }), 'Her gün 02:00–08:00');
  assert.equal(schedulerSummary({ enabled: true, start_time: '01:30', days: [5, 6] }), 'Hafta sonu 01:30’de başlar');
  assert.equal(afterDoneLabel('shutdown'), 'Bilgisayarı kapat');
  assert.equal(afterDoneLabel('bogus'), 'Hiçbir şey');
  assert.equal(isPowerAction('sleep'), true);
  assert.equal(isPowerAction('notify'), false);
});

test('scheduler: next-run text and power-action countdown', async () => {
  const { nextRunText, secondsLeft, pendingActionText } = await load('logic/scheduler.js');
  const now = new Date(2026, 10, 26, 22, 0);            // Thursday
  assert.equal(nextRunText(new Date(2026, 10, 26, 23, 5).toISOString(), now), 'Bugün 23:05');
  assert.equal(nextRunText(new Date(2026, 10, 27, 2, 0).toISOString(), now), 'Yarın 02:00');
  assert.equal(nextRunText(new Date(2026, 10, 29, 2, 0).toISOString(), now), 'Pazar 02:00');
  assert.match(nextRunText(new Date(2026, 11, 10, 2, 0).toISOString(), now), /^10 Ara 02:00$/);
  assert.equal(nextRunText(null, now), '');
  assert.equal(nextRunText('nope', now), '');
  const t0 = Date.UTC(2026, 10, 26, 12, 0, 0);
  assert.equal(secondsLeft(new Date(t0 + 59500).toISOString(), t0), 60);
  assert.equal(secondsLeft(new Date(t0 - 5000).toISOString(), t0), 0);
  assert.equal(secondsLeft('bad', t0), 0);
  assert.equal(pendingActionText('sleep', 42), 'Bilgisayar 42 sn içinde uyku moduna geçecek');
  assert.equal(pendingActionText('shutdown', 7.4), 'Bilgisayar 7 sn içinde kapatılacak');
});

test('settings catalog: quality labels follow the contract and new defaults exist', async () => {
  const { VIDEO_HEIGHTS, DEFAULT_SETTINGS } = await load('logic/settings.js');
  const { heightLabel } = await load('logic/downloads.js');
  for (const option of VIDEO_HEIGHTS.filter(o => o.id > 0)) assert.equal(option.label, heightLabel(option.id));
  assert.equal(VIDEO_HEIGHTS[0].id, 0);
  assert.equal(DEFAULT_SETTINGS.ui.show_progress_window, true);
  assert.equal(DEFAULT_SETTINGS.ui.close_window_on_complete, false);
  assert.equal(DEFAULT_SETTINGS.download.notify_on_complete, true);
  assert.equal(DEFAULT_SETTINGS.download.scan_with_clamav, false);
  assert.equal(DEFAULT_SETTINGS.download.monitor_clipboard, true);
  assert.deepEqual(DEFAULT_SETTINGS.scheduler, { enabled: false, start_time: '', stop_time: '', days: [0, 1, 2, 3, 4, 5, 6], after_done: 'none' });
});

test('router parses and builds query routes', async () => {
  const { parseRoute, buildSearch } = await load('router.js');
  const id = '3f2b8c1e-4a5d-4e6f-8a9b-0c1d2e3f4a5b';
  assert.deepEqual(parseRoute('?view=settings'), { view: 'settings', job: null });
  assert.deepEqual(parseRoute(`?job=${id}`), { view: 'transcripts', job: id });
  assert.deepEqual(parseRoute(`?view=downloads&job=${id}`), { view: 'downloads', job: null });
  assert.deepEqual(parseRoute('?job=../../etc', 'new'), { view: 'new', job: null });
  assert.deepEqual(parseRoute('', 'settings'), { view: 'settings', job: null });
  assert.deepEqual(parseRoute('?view=evil'), { view: null, job: null });
  assert.equal(buildSearch({ view: 'transcripts', job: id }), `?view=transcripts&job=${id}`);
  assert.equal(buildSearch({ view: 'new', job: id }), '?view=new');
  assert.equal(buildSearch({ view: 'bogus' }), '?view=downloads');
});

test('model catalog uses the agreed labels and sizes', async () => {
  const { MODELS } = await load('logic/settings.js');
  assert.deepEqual(Object.fromEntries(MODELS.map(m => [m.id, m.label])), {
    tiny: 'Deneme', turbo: 'Hızlı', small: 'Dengeli', medium: 'Detaylı', 'large-v3': 'En detaylı',
  });
  assert.deepEqual(Object.fromEntries(MODELS.map(m => [m.id, m.size])), {
    tiny: '~75 MB', turbo: '~1,6 GB', small: '~460 MB', medium: '~1,5 GB', 'large-v3': '~3 GB',
  });
});

test('transcribe settings payload is normalized for PUT /api/settings', async () => {
  const { transcribePayload, parseExtensions, deepMerge, clampInt } = await load('logic/settings.js');
  assert.deepEqual(transcribePayload({ model: 'medium', language: 'en', transcription_profile: 'verbatim', hotwords: '  mitokondri ' }),
    { transcribe: { model: 'medium', language: 'en', transcription_profile: 'verbatim', hotwords: 'mitokondri' } });
  assert.deepEqual(transcribePayload({ model: 'gpt', language: 'xx', transcription_profile: '?', hotwords: null }),
    { transcribe: { model: 'small', language: 'tr', transcription_profile: 'lecture', hotwords: '' } });
  assert.equal(transcribePayload({ hotwords: 'x'.repeat(3000) }).transcribe.hotwords.length, 2000);
  assert.deepEqual(parseExtensions('html, .PHP  json;json  bad/ext'), ['html', 'php', 'json']);
  assert.deepEqual(deepMerge({ a: { b: 1, c: 2 }, l: [1] }, { a: { c: 3 }, l: [2] }), { a: { b: 1, c: 3 }, l: [2] });
  assert.equal(clampInt('20', 1, 16, 8), 16);
  assert.equal(clampInt('abc', 1, 16, 8), 8);
});

test('settings patch queue debounces and merges into one PUT payload', async () => {
  const { createPatchQueue } = await load('logic/settings.js');
  let now = 0;
  const timers = [];
  const setTimer = (fn, ms) => { const t = { fn, at: now + ms, live: true }; timers.push(t); return t; };
  const clearTimer = t => { t.live = false; };
  const advance = ms => {
    now += ms;
    for (const t of timers) if (t.live && t.at <= now) { t.live = false; t.fn(); }
  };
  const sent = [];
  const queue = createPatchQueue(payload => { sent.push(payload); return Promise.resolve(payload); }, { delay: 400, setTimer, clearTimer });
  queue.queue({ transcribe: { model: 'tiny' } });
  advance(300);
  queue.queue({ transcribe: { model: 'medium', language: 'en' } });
  advance(300);
  queue.queue({ ui: { last_view: 'new' } });
  assert.equal(sent.length, 0, 'nothing sent while changes keep coming');
  advance(399);
  assert.equal(sent.length, 0);
  advance(1);
  assert.deepEqual(sent, [{ transcribe: { model: 'medium', language: 'en' }, ui: { last_view: 'new' } }]);
  assert.equal(queue.pending(), null);
  queue.queue({ download: { connections: 4 } });
  await queue.flush();
  assert.deepEqual(sent[1], { download: { connections: 4 } });
  advance(1000);
  assert.equal(sent.length, 2, 'flush cancels the pending timer');
});

test('extension: Turkish case suffixes follow pronunciation of browser names', async () => {
  const { withSuffix, joinNames } = await load('logic/extension.js');
  assert.equal(withSuffix('Brave', 'dat'), "Brave'e");
  assert.equal(withSuffix('Brave Origin', 'dat'), "Brave Origin'e");
  assert.equal(withSuffix('Chrome', 'dat'), "Chrome'a");
  assert.equal(withSuffix('Chromium', 'gen'), "Chromium'un");
  assert.equal(withSuffix('Brave', 'gen'), "Brave'in");
  assert.equal(withSuffix('Edge', 'acc'), "Edge'i");
  assert.equal(withSuffix('Brave Origin', 'loc'), "Brave Origin'de");
  assert.equal(withSuffix('Chrome', 'loc'), "Chrome'da");
  assert.equal(withSuffix('Vivaldi', 'dat'), "Vivaldi'ye");
  assert.equal(withSuffix('Opera', 'gen'), "Opera'nın");
  assert.equal(withSuffix('', 'dat'), '');
  assert.equal(withSuffix('Brave', 'unknown'), 'Brave');
  assert.equal(joinNames(['Brave']), 'Brave');
  assert.equal(joinNames(['Brave', 'Chrome']), 'Brave ve Chrome');
  assert.equal(joinNames(['Brave', 'Edge', 'Chrome']), 'Brave, Edge ve Chrome');
  assert.equal(joinNames([]), '');
});

test('extension: browser status maps to a label and tone', async () => {
  const { browserState } = await load('logic/extension.js');
  const base = { id: 'brave-origin', name: 'Brave Origin', installed: true, autoload_configured: false, running: true, loaded: false };
  assert.deepEqual(browserState({ ...base, loaded: true }), { key: 'loaded', tone: 'success', label: 'Uzantı yüklü ✓' });
  assert.equal(browserState({ ...base, autoload_configured: true }).key, 'restart');
  assert.match(browserState({ ...base, autoload_configured: true }).label, /yeniden başlatılınca etkinleşir/);
  assert.equal(browserState({ ...base, autoload_configured: true, running: false, loaded: null }).key, 'configured');
  assert.match(browserState({ ...base, autoload_configured: true, running: false }).label, /açılınca etkinleşir/);
  // after MultiTool restarted it and the browser cannot be inspected, it is shown as done
  assert.equal(browserState({ ...base, autoload_configured: true, loaded: null }, { restarted: true }).key, 'restarted');
  assert.equal(browserState({ ...base, autoload_configured: true, loaded: false }, { restarted: true }).key, 'restart');
  assert.deepEqual(browserState(base), { key: 'missing', tone: 'muted', label: 'Uzantı kurulu değil' });
  assert.equal(browserState({ ...base, loaded: null }).key, 'missing');
  assert.equal(browserState({ ...base, installed: false }).key, 'absent');
  assert.equal(browserState(null).key, 'absent');
});

test('extension: button label, nudge rule and restart prompt', async () => {
  const { installLabel, allLoaded, shouldNudge, restartPrompt, subjectName } = await load('logic/extension.js');
  const brave = { id: 'brave-origin', name: 'Brave Origin', installed: true, autoload_configured: false, running: true, loaded: false };
  const chrome = { id: 'chrome', name: 'Chrome', installed: true, autoload_configured: false, running: false, loaded: null };
  const edge = { id: 'edge', name: 'Edge', installed: false };
  assert.equal(installLabel({ browsers: [brave, edge] }), "Uzantıyı Brave Origin'e ekle");
  assert.equal(installLabel({ browsers: [{ ...brave, id: 'chrome', name: 'Chrome' }] }), "Uzantıyı Chrome'a ekle");
  assert.equal(installLabel({ browsers: [brave, chrome] }), 'Uzantıyı tarayıcıya ekle');
  assert.equal(installLabel(null), 'Uzantıyı tarayıcıya ekle');
  assert.equal(subjectName({ browsers: [brave, edge] }), 'Brave Origin');
  assert.equal(subjectName({ browsers: [brave, chrome] }), '');
  assert.equal(allLoaded({ browsers: [{ ...brave, loaded: true }, edge] }), true);
  assert.equal(allLoaded({ browsers: [{ ...brave, loaded: true }, chrome] }), false);
  assert.equal(allLoaded({ browsers: [edge] }), false);

  assert.equal(shouldNudge({ browsers: [brave] }), true);
  assert.equal(shouldNudge({ browsers: [brave] }, true), false, 'dismissed');
  assert.equal(shouldNudge({ browsers: [{ ...brave, autoload_configured: true }] }), false);
  assert.equal(shouldNudge({ browsers: [{ ...brave, loaded: true }, chrome] }), false, 'already in one browser');
  assert.equal(shouldNudge({ browsers: [edge] }), false, 'no browser installed');
  assert.equal(shouldNudge(null), false);

  const one = restartPrompt(['Brave']);
  assert.equal(one.message, "Brave'in yeniden başlatılması gerekiyor. Açık sekmelerin geri yüklenir. Şimdi yeniden başlatılsın mı?");
  assert.equal(one.confirmLabel, 'Yeniden başlat');
  assert.equal(one.cancelLabel, 'Sonra');
  assert.match(restartPrompt(['Brave', 'Chrome']).message, /^Brave ve Chrome'un yeniden/);
  assert.match(restartPrompt([]).message, /^Tarayıcının yeniden/);
});

test('extension: poll verdict after a restart', async () => {
  const { pollVerdict, POLL_MAX_ATTEMPTS, NULL_SETTLE_ATTEMPTS } = await load('logic/extension.js');
  const status = (...browsers) => ({ browsers: browsers.map(b => ({ installed: true, ...b })) });
  const ids = ['brave-origin'];
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: true, loaded: true }), ids, 1), 'loaded');
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: false, loaded: false }), ids, 1), 'wait');
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: true, loaded: false }), ids, POLL_MAX_ATTEMPTS), 'failed');
  // loaded stays null: stop early once the browser runs again
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: true, loaded: null }), ids, NULL_SETTLE_ATTEMPTS - 1), 'wait');
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: true, loaded: null }), ids, NULL_SETTLE_ATTEMPTS), 'restarted');
  assert.equal(pollVerdict(status({ id: 'brave-origin', running: false, loaded: null }), ids, POLL_MAX_ATTEMPTS), 'restarted');
  // only the requested browsers count
  const mixed = status({ id: 'brave-origin', running: true, loaded: true }, { id: 'chrome', running: false, loaded: false });
  assert.equal(pollVerdict(mixed, ids, 1), 'loaded');
  assert.equal(pollVerdict(mixed, [], 1), 'wait');
  assert.equal(pollVerdict(null, ids, 1), 'wait');
  assert.equal(pollVerdict(null, ids, POLL_MAX_ATTEMPTS), 'restarted');
  assert.equal(POLL_MAX_ATTEMPTS * 2, 30, '~30 s at 2 s per poll');
});

test('extension: manual steps and code/kbd splitting', async () => {
  const { manualSteps, splitStep, extensionsUrl } = await load('logic/extension.js');
  const folder = '/home/u/My Apps/MultiTool/browser-extension';
  const steps = manualSteps(undefined, folder, { id: 'brave-origin', name: 'Brave Origin' });
  assert.equal(steps.length, 4);
  assert.equal(steps[0], "Brave Origin'de adres çubuğuna brave://extensions yaz ve Enter’a bas.");
  assert.match(steps[1], /Geliştirici modu/);
  assert.match(steps[2], /Paketlenmemiş öğe yükle/);
  assert.ok(steps[3].endsWith(folder));
  assert.match(manualSteps([], folder, { id: 'chrome', name: 'Chrome' })[0], /^Chrome'da adres çubuğuna chrome:\/\/extensions/);
  assert.match(manualSteps(null, folder, null)[0], /^Brave'de .*brave:\/\/extensions/);
  assert.deepEqual(manualSteps(['  Bir ', '', 7, 'İki'], folder, null), ['Bir', 'İki'], 'server steps win');
  assert.equal(extensionsUrl('edge'), 'edge://extensions');
  assert.equal(extensionsUrl('chromium'), 'chrome://extensions');
  assert.equal(extensionsUrl('brave'), 'brave://extensions');

  assert.deepEqual(splitStep(steps[0], folder), [
    { text: "Brave Origin'de adres çubuğuna ", kind: 'text' },
    { text: 'brave://extensions', kind: 'code' },
    { text: ' yaz ve Enter’a bas.', kind: 'text' },
  ]);
  const last = splitStep(steps[3], folder);
  assert.deepEqual(last.filter(p => p.kind !== 'text').map(p => [p.kind, p.text]), [['kbd', 'Ctrl+L'], ['code', folder]]);
  assert.equal(last.map(p => p.text).join(''), steps[3], 'lossless');
  assert.deepEqual(splitStep('Düz metin', ''), [{ text: 'Düz metin', kind: 'text' }]);
  assert.deepEqual(splitStep('', folder), []);
  // regex characters in the path are matched literally
  const odd = '/tmp/a+b (1)/ext';
  assert.deepEqual(splitStep(`yol: ${odd}`, odd).map(p => p.kind), ['text', 'code']);
});

test('v3.2 media helpers: list URLs, outputs, folder labels and collection body', async () => {
  const m = await load('logic/media.js');
  assert.equal(m.listKind('https://www.youtube.com/playlist?list=PLx1'), 'playlist');
  assert.equal(m.listKind('https://youtube.com/@kanal'), 'channel');
  assert.equal(m.listKind('https://www.youtube.com/@kanal/videos'), 'channel');
  assert.equal(m.listKind('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLx1'), null);
  assert.equal(m.listKind('https://example.com/@kanal'), null);
  assert.equal(m.playlistOf('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLx1'), 'https://www.youtube.com/playlist?list=PLx1');
  assert.equal(m.playlistOf('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ'), null);

  assert.equal(m.folderLabel('/home/u/İndirilenler/Müzik', '/home/u'), '~/İndirilenler/Müzik');
  assert.equal(m.folderLabel('', '/home/u'), 'Varsayılan indirme klasörü');
  assert.equal(m.homeOf('/home/u/Downloads'), '/home/u');
  assert.equal(m.initialFolder({ download: { last_folder: '/a', folder: '/b' } }, {}), '/a');
  assert.equal(m.initialFolder({ download: { last_folder: '', folder: '' } }, { download_folder: '/d' }), '/d');

  assert.deepEqual(m.mediaChoice({ kind: 'video', videoFormat: 'mp4', height: 4320, transcript: true, alsoAudio: true, whisper: true }),
    { kind: 'video', audio_format: 'auto', video_format: 'mp4', video_height: 4320, format_id: '', subtitles: true, also_audio: true, whisper_fallback: true });
  assert.equal(m.mediaChoice({ kind: 'video', height: 99999 }).video_height, 8640);
  assert.equal(m.mediaChoice({ kind: 'video', whisper: true }).whisper_fallback, false, 'whisper only with a transcript');
  assert.deepEqual(m.mediaChoice({ kind: 'transcript', whisper: false }).subtitles, true);
  assert.equal(m.mediaChoice({ kind: 'audio', alsoAudio: true }).also_audio, false);

  assert.match(m.captionNote({ has_captions: true, captions: { language: 'tr', automatic: true } }, false), /otomatik altyazı var \(tr\)/);
  assert.match(m.captionNote({ has_captions: false }, true), /Whisper/);

  const entries = [
    { url: 'u1', title: 'İlk Şarkı', duration: 120 },
    { url: 'u2', title: 'ikinci', duration: 60 },
    { url: 'u3', title: 'Üçüncü', duration: null },
  ];
  assert.deepEqual(m.filterEntries(entries, 'şarkı').map(e => e.url), ['u1']);
  assert.deepEqual(m.filterEntries(entries, 'İKİNCİ').map(e => e.url), ['u2']);
  const selected = new Set(['u1', 'u3']);
  assert.match(m.selectionSummary(entries, selected), /^2 \/ 3 video seçili · toplam /);
  assert.equal(m.outputsSummary({ video: true, audio: true, transcript: true, height: 1080 }),
    'Her video için 1080p video, ayrı ses dosyası ve transkript (.srt + .txt) kaydedilir.');
  assert.equal(m.outputsSummary({ video: false, audio: true, transcript: false }), 'Her video için en iyi ses kaydedilir.');
  assert.equal(m.outputsSummary({}), '');
  const body = m.collectionBody({ entries, selected, title: 'L', targetDir: '/x', video: false, audio: true,
    transcript: true, whisper: true, height: 720, start: false });
  assert.deepEqual(body.items, [{ url: 'u1', title: 'İlk Şarkı', index: 1, duration: 120 }, { url: 'u3', title: 'Üçüncü', index: 3 }]);
  assert.equal(body.whisper_fallback, true);
  assert.equal(body.start, false);
  assert.equal(body.video_height, 720);

  assert.equal(m.groupText({ group: { title: 'Liste', index: 3, total: 20 } }), 'Liste · 3/20');
  assert.equal(m.groupText({}), '');
  assert.deepEqual(m.extraLabels({ extra_files: [{ name: 'a.tr.srt', path: '/p/a.tr.srt' }, { name: 'a.m4a' }] }).map(x => x.label), ['SRT', 'M4A']);
  assert.equal(m.waitingText('Bekle…', 0, 3500), 'Bekle… 3 sn');
  assert.equal(m.waitingText('Bekle…', 0, 200), 'Bekle…');
});

test('v3.5 list size and progress texts', async () => {
  const g = await load('logic/group.js');
  const GB = 1024 ** 3;
  const rates = { video: { 0: [8e6, 16e6], 1080: [2e6, 4e6], 720: [1e6, 2e6], 360: [4e5, 8e5] }, audio: [1.2e5, 1.6e5],
    transcript_bytes: 60000, unknown_seconds: 600, short_seconds: 40 };
  const entries = [{ url: 'a', duration: 1000 }, { url: 'b', duration: 500 }, { url: 's', short: true }];
  const size = (urls, options) => g.estimateSize(entries, new Set(urls), rates, options);
  assert.deepEqual(size(['a', 'b'], { video: true, height: 1080 }), { low: 375e6, high: 750e6, seconds: 1500, unknown: 0 });
  assert.equal(size(['a'], { video: true, height: 900 }).low, 125e6, 'next quality below');
  assert.equal(size(['a'], { video: true, height: 144 }).low, 5e7, 'smallest known quality');
  assert.equal(size(['a'], { video: true, height: 0 }).low, 1e9, 'best quality');
  assert.equal(size(['s'], { video: true, height: 0 }).high, 2e7, 'shorts: 40 s of at most 1080p');
  assert.equal(size(['a', 's'], { video: true, height: 1080 }).seconds, 1040, 'not the length of long videos');
  assert.equal(size([], { video: true }).high, 0);
  assert.equal(g.estimateSize(entries, new Set(['a']), undefined, { video: true }).high, 0, 'older server');
  assert.equal(g.sizeRange([1.5 * GB, 3 * GB]), '≈ 1,5 – 3 GB');
  assert.equal(g.sizeRange([0, 0]), '');
  assert.match(g.sizeSummary({ low: GB, high: 2 * GB, seconds: 3600 }, 50 * GB), /^Toplam boyut ≈ 1 – 2 GB · .* · diskte 50 GB boş$/);
  assert.deepEqual([g.diskState({ low: 5, high: 9 }, 4), g.diskState({ low: 3, high: 9 }, 4), g.diskState({ low: 1, high: 2 }, 4),
    g.diskState({ low: 5, high: 9 }, null)], ['full', 'tight', '', '']);
  const group = { title: 'Kanal', total: 12, kind: 'video', status: 'active', percent: 42, estimated: true, eta_seconds: 90,
    downloaded_bytes: GB, total_bytes: 2 * GB, waiting_for: '', counts: { completed: 4, running: 3, waiting: 3, paused: 0, failed: 0, cancelled: 2 } };
  assert.equal(g.groupCount(group), '4 / 10 video bitti');
  assert.equal(g.groupBytes(group), '1 GB / ≈ 2 GB');
  assert.equal(g.groupEta(group), '≈ 1 dk 30 sn kaldı');
  assert.equal(g.groupEta({ ...group, status: 'paused' }), '');
  assert.deepEqual(g.groupChips(group).map(x => x.text), ['3 iniyor', '3 sırada', '4 bitti', '2 iptal']);
  assert.equal(g.groupStatus(group).tone, 'accent');
  assert.equal(g.groupStatus({ ...group, waiting_for: 'bot' }).text, 'YouTube bekleniyor');
  assert.match(g.botText(125), /2 dk 5 sn sonra/);
  assert.match(g.botText(0), /şimdi bir video deneniyor/);
  assert.equal(g.currentLine({ status: 'downloading', total_bytes: 100, downloaded_bytes: 50, speed_bps: 0 }).startsWith('%50'), true);
});

test('v3.5 list progress window and fine settings are wired', async () => {
  const html = fs.readFileSync(path.join(STATIC, '../mini.html'), 'utf8');
  const code = fs.readFileSync(path.join(STATIC, 'mini/group.js'), 'utf8');
  const ids = code.match(/for \(const id of \[([\s\S]*?)\]\) el\[id\]/)[1].match(/'([^']+)'/g).map(x => x.slice(1, -1));
  for (const id of ids) assert.ok(html.includes(`id="gr-${id}"`), `gr-${id}`);
  assert.match(fs.readFileSync(path.join(STATIC, 'mini/shared.js'), 'utf8'), /screen-group/);
  const page = fs.readFileSync(path.join(STATIC, '../index.html'), 'utf8');
  for (const id of ['bot-banner', 'bot-title', 'bot-info', 'bot-browser', 'bot-retry', 'grp-list', 'dl-retry-all', 'dl-retry-count', 'ld-size',
    'dl-selection', 'dl-selection-actions', 'bot-verify', 'set-yt-pace', 'set-yt-browser', 'set-yt-delay', 'set-yt-delay-out', 'set-skip-have', 'set-list-folder', 'set-list-number', 'set-name-style',
    'set-embed-meta', 'set-embed-cover', 'set-sponsor']) assert.equal(page.split(`id="${id}"`).length, 2, id);
  const { DEFAULT_SETTINGS, YOUTUBE_BROWSERS, FILENAME_STYLES, SPONSORBLOCK } = await load('logic/settings.js');
  const server = fs.readFileSync(path.join(__dirname, '../app/settings.py'), 'utf8')
    + fs.readFileSync(path.join(__dirname, '../app/sources.py'), 'utf8');
  for (const item of [...YOUTUBE_BROWSERS, ...FILENAME_STYLES, ...SPONSORBLOCK]) assert.ok(server.includes(`'${item.id}'`), item.id);
  assert.equal(DEFAULT_SETTINGS.download.youtube_browser, 'none', 'opt-in');
});

test('v3.6 sections: stopped downloads stand below the queue and above the finished ones', async () => {
  const d = await load('logic/downloads.js');
  const list = [['1', 'completed'], ['2', 'queued'], ['3', 'paused'], ['4', 'downloading'], ['5', 'failed'], ['6', 'queued'],
    ['7', 'paused', true], ['8', 'cancelled'], ['9', 'merging']].map(([id, status, in_queue]) => ({ id, status, in_queue }));
  const parts = d.arrange(list);
  assert.deepEqual(parts.map(p => [p.id, p.records.map(r => r.id).join('')]), [['active', '49'], ['queued', '762'], ['paused', '3'],
    ['failed', '5'], ['completed', '1'], ['cancelled', '8']]);
  const order = parts.map(p => p.id);
  assert.ok(order.indexOf('paused') > order.indexOf('queued') && order.indexOf('paused') < order.indexOf('completed'));
  assert.deepEqual(d.actionable(list, 'pause'), ['2', '4', '6', '7']);
  assert.deepEqual(d.actionable(list, 'retry'), ['5', '8']);
  assert.equal(d.actionable(list, 'remove').length, 9);
  assert.deepEqual(d.actionable(list, 'format'), []);
});

test('v3.6 list confirmation: count, size, time, data per hour', async () => {
  const g = await load('logic/group.js');
  const job = { count: 400, speed_bps: 1e6, pace_seconds: 3000, estimate: { seconds: 16000, video: { 0: [4e9, 8e9], 1080: [2e9, 6e9], 720: [1e9, 2e9] },
    audio: [1e8, 2e8], transcript: [1e6, 2e6] } };
  const all = g.forecast(job, { output: 'video', height: 1080 });
  assert.deepEqual([all.count, all.low, all.high, all.takes, all.seconds], [400, 2e9, 6e9, 4000, 16000]);
  assert.equal(Math.round(all.perHour), 3.6e9);
  assert.equal(g.forecast(job, { output: 'video', height: 900 }).low, 1e9);
  assert.equal(g.forecast(job, { output: 'audio' }).takes, 3000, 'the pace is slower than the line');
  const some = g.forecast(job, { output: 'video', height: 0, limit: 100 });
  assert.deepEqual([some.count, some.low, some.seconds], [100, 1e9, 4000]);
  const unknown = g.forecast({ count: 3, speed_bps: 0, estimate: null }, {});
  assert.deepEqual([unknown.high, unknown.takes, unknown.measured], [0, 0, false]);
  assert.deepEqual([g.hours(20), g.hours(600), g.hours(5400), g.hours(7200)], ['', '10 dk', '1 sa 30 dk', '2 sa']);
  const html = fs.readFileSync(path.join(STATIC, '../mini.html'), 'utf8');
  const code = fs.readFileSync(path.join(STATIC, 'mini/confirm.js'), 'utf8');
  for (const id of code.match(/for \(const id of \[([\s\S]*?)\]\) el\[id\]/)[1].match(/'([^']+)'/g)) assert.ok(html.includes(`id="cf-${id.slice(1, -1)}"`), id);
});

test('channel playlists: tab of a link, one collection per playlist, failures reported', async () => {
  const { channelTab } = await load('logic/media.js');
  assert.equal(channelTab('https://www.youtube.com/@k'), 'all');
  assert.equal(channelTab('https://www.youtube.com/@k/shorts'), 'shorts');
  assert.equal(channelTab('https://www.youtube.com/@k/podcasts'), 'playlists');
  const { submitCollections } = await load('collections.js');
  const calls = [];
  const post = async (path, body) => {
    calls.push([path, body]);
    if (path === '/api/media/list') {
      if (body.url === 'bad') throw new Error('x');
      return { kind: 'playlist', title: `L-${body.url}`, entries: [{ url: `${body.url}/1` }, { url: `${body.url}/2` }] };
    }
    return { created: body.items.length, duplicates: 0, folder: '/f', records: [] };
  };
  const data = { kind: 'playlists', title: 'Kanal', entries: ['a', 'bad', 'c', 'skip'].map(url => ({ url, title: url })) };
  const result = await submitCollections(post, data, new Set(['a', 'bad', 'c']), { targetDir: '/f', video: true, start: true });
  assert.deepEqual([result.created, result.failed], [4, ['bad']]);
  const made = calls.filter(call => call[0] === '/api/downloads/collection').map(call => call[1]);
  assert.deepEqual(made.map(body => [body.title, body.subfolder, body.items.length]), [['L-a', true, 2], ['L-c', true, 2]]);
  await assert.rejects(submitCollections(post, data, new Set(['bad']), {}), /okunamadı/);
  const plain = await submitCollections(post, { kind: 'playlist', title: 'T', entries: [{ url: 'u' }] }, new Set(['u']), { targetDir: '/f' });
  assert.equal(plain.created, 1);
});
