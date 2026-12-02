import assert from 'node:assert/strict';
import {test} from 'node:test';

import {
  cookieHeader,
  downloadBody,
  downloadProgress,
  filenameHint,
  formatBytes,
  formatEta,
  httpUrl,
  modelLabel,
  transcribeBody,
  videoQualityOptions,
} from '../core.js';
import {
  isMediaResponse,
  isYtdlpSite,
  mergeCandidates,
  pickMenuUrl,
  rankCandidates,
  streamType,
} from '../sources.js';

test('httpUrl accepts only http(s) without credentials', () => {
  assert.equal(httpUrl('https://a.com/x'), 'https://a.com/x');
  assert.equal(httpUrl('/x', 'https://a.com/y'), 'https://a.com/x');
  assert.equal(httpUrl('blob:https://a.com/1'), null);
  assert.equal(httpUrl('https://u:p@a.com/'), null);
  assert.equal(httpUrl('javascript:alert(1)'), null);
  assert.equal(httpUrl(''), null);
});

test('streamType / isMediaResponse classify manifests, files and segments', () => {
  assert.equal(streamType('https://a.com/master.m3u8'), 'hls');
  assert.equal(streamType('https://a.com/play', 'application/vnd.apple.mpegurl'), 'hls');
  assert.equal(streamType('https://a.com/manifest.mpd'), 'dash');
  assert.equal(streamType('https://a.com/v.mp4'), 'file');
  assert.equal(streamType('https://a.com/stream', 'audio/mpeg'), 'file');
  assert.equal(isMediaResponse('https://a.com/seg-1.m4s', 'video/iso.segment'), false);
  assert.equal(isMediaResponse('https://a.com/seg-1.ts', 'video/mp2t'), false);
  assert.equal(isMediaResponse('https://a.com/page.html', 'text/html'), false);
  assert.equal(isMediaResponse('blob:https://a.com/1'), false);
});

test('mergeCandidates de-duplicates and fills in MIME later', () => {
  const merged = mergeCandidates(
    [{url: 'https://a.com/v.mp4'}],
    [{url: 'https://a.com/v.mp4', mime: 'video/mp4'}, {url: 'https://a.com/x.m3u8'}, {url: 'blob:x'}],
  );
  assert.equal(merged.length, 2);
  assert.equal(merged[0].mime, 'video/mp4');
  assert.equal(merged[1].type, 'hls');
  assert.equal(mergeCandidates([], Array.from({length: 60}, (_, i) => ({url: `https://a.com/${i}.mp4`}))).length, 40);
});

test('yt-dlp sites rank the page URL first ("Sayfa adresi")', () => {
  assert.equal(isYtdlpSite('https://www.youtube.com/watch?v=1'), true);
  assert.equal(isYtdlpSite('https://m.youtube.com/watch?v=1'), true);
  assert.equal(isYtdlpSite('https://notyoutube.com/'), false);
  const ranked = rankCandidates({
    pageUrl: 'https://www.youtube.com/watch?v=abc',
    dom: [],
    network: [{url: 'https://rr1.googlevideo.com/videoplayback?id=1', mime: 'video/mp4'}],
  });
  assert.equal(ranked[0].url, 'https://www.youtube.com/watch?v=abc');
  assert.equal(ranked[0].label, 'Sayfa adresi');
  assert.equal(ranked.length, 1);
});

test('other sites: element sources, then manifests, then network files, page last', () => {
  const ranked = rankCandidates({
    pageUrl: 'https://lms.example.edu/lecture/5',
    dom: [{url: 'https://cdn.example.edu/l5.mp4'}],
    network: [
      {url: 'https://cdn.example.edu/other.mp4', mime: 'video/mp4'},
      {url: 'https://cdn.example.edu/hls/master.m3u8'},
    ],
  });
  assert.deepEqual(
    ranked.map((item) => item.url),
    [
      'https://cdn.example.edu/l5.mp4',
      'https://cdn.example.edu/hls/master.m3u8',
      'https://cdn.example.edu/other.mp4',
      'https://lms.example.edu/lecture/5',
    ],
  );
  assert.match(ranked[1].label, /^HLS akışı/);
  assert.equal(ranked.at(-1).label, 'Sayfa adresi');
});

test('pickMenuUrl prefers links, then real src, then ranked candidates for blob media', () => {
  assert.equal(pickMenuUrl({linkUrl: 'https://a.com/f.zip', pageUrl: 'https://a.com/'}), 'https://a.com/f.zip');
  assert.equal(pickMenuUrl({srcUrl: 'https://a.com/v.mp4', pageUrl: 'https://a.com/'}), 'https://a.com/v.mp4');
  const ranked = rankCandidates({pageUrl: 'https://a.com/watch', network: [{url: 'https://a.com/m.m3u8'}]});
  assert.equal(pickMenuUrl({srcUrl: 'blob:https://a.com/1', pageUrl: 'https://a.com/watch'}, ranked), 'https://a.com/m.m3u8');
  assert.equal(
    pickMenuUrl({srcUrl: 'blob:x', pageUrl: 'https://www.youtube.com/watch?v=1'}, rankCandidates({pageUrl: 'https://www.youtube.com/watch?v=1'})),
    'https://www.youtube.com/watch?v=1',
  );
});

test('transcribeBody never carries model/language (server uses saved settings)', () => {
  const body = transcribeBody({url: 'https://a.com/v.mp4', pageUrl: 'https://a.com/', title: 'Ders', headers: {cookie: 'a=b'}});
  assert.deepEqual(Object.keys(body).sort(), ['headers', 'open_app', 'page_url', 'title', 'url']);
  assert.equal(body.open_app, true);
});

test('downloadBody shapes the contract body', () => {
  const media = downloadBody({
    url: 'https://a.com/watch',
    mode: 'media',
    media: {kind: 'video', video_format: 'mkv', video_height: '720'},
  });
  assert.deepEqual(media.media, {kind: 'video', audio_format: 'auto', video_format: 'mkv', video_height: 720, format_id: ''});
  assert.equal(media.source, 'extension');
  assert.equal(media.connections, null);
  const file = downloadBody({url: 'https://a.com/f.zip', mode: 'file', media: {kind: 'video'}});
  assert.equal(file.media, null);
});

test('small formatting helpers', () => {
  assert.equal(cookieHeader([{name: 'a', value: '1'}, {name: 'b', value: ''}]), 'a=1; b=');
  assert.equal(cookieHeader(null), '');
  assert.equal(filenameHint({filename: '/home/u/İndirilenler/x.iso'}), 'x.iso');
  assert.equal(filenameHint({finalUrl: 'https://a.com/d/ders%201.mp4?x=1'}), 'ders 1.mp4');
  assert.equal(formatBytes(1536), '1,5 KB');
  assert.equal(formatBytes(0), '');
  assert.equal(formatEta(45), '45 sn');
  assert.equal(formatEta(3700), '1 sa 2 dk');
  assert.equal(downloadProgress({status: 'downloading', total_bytes: 200, downloaded_bytes: 50}), 0.25);
  assert.equal(downloadProgress({status: 'downloading', total_bytes: null, downloaded_bytes: 50}), null);
  assert.equal(modelLabel('medium'), 'Detaylı');
  assert.equal(modelLabel('large-v3'), 'En detaylı');
  assert.equal(modelLabel('turbo'), 'Hızlı');
});
