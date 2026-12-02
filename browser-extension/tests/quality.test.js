import assert from 'node:assert/strict';
import {test} from 'node:test';

import {
  AUDIO_LABEL,
  MAX_VIDEO_HEIGHT,
  approxSize,
  audioMedia,
  audioSummary,
  downloadBody,
  qualityLabel,
  videoQualityOptions,
} from '../core.js';

const MB = 1024 * 1024;
const GB = 1024 * MB;

test('quality labels follow the contract (8K … HD, fps ≥ 50 suffix)', () => {
  assert.equal(qualityLabel(4320), '4320p · 8K');
  assert.equal(qualityLabel(2160), '2160p · 4K');
  assert.equal(qualityLabel(1440), '1440p · 2K');
  assert.equal(qualityLabel(1080), '1080p · Full HD');
  assert.equal(qualityLabel(720), '720p · HD');
  assert.equal(qualityLabel(480), '480p');
  assert.equal(qualityLabel(360, 30), '360p');
  assert.equal(qualityLabel(1080, 60), '1080p60 · Full HD');
  assert.equal(qualityLabel(2160, 59.94), '2160p60 · 4K');
  assert.equal(qualityLabel(720, 48), '720p · HD');
  assert.equal(qualityLabel(720, 50), '720p50 · HD');
  assert.equal(qualityLabel(0), '');
  assert.equal(approxSize(1.2 * GB), '~1,2 GB');
  assert.equal(approxSize(0), '');
});

test('video options: unique heights best-first, up to 8K, "En iyi (<top>)" first', () => {
  const probe = {
    video: [
      {id: '137', height: 1080, fps: 30, filesize: 100 * MB, has_audio: false},
      {id: '22', height: 720, fps: 30, filesize: 0, has_audio: true},
      {id: '136', height: 720, fps: 30, filesize: 40 * MB, has_audio: false},
      {id: '299', height: 1080, fps: 60, filesize: 150 * MB, has_audio: false},
      {id: '571', height: 4320, fps: 60, filesize: 1.1 * GB, has_audio: false},
      {id: '401', height: 2160, fps: 60, filesize: 0, has_audio: false},
      {id: '18', height: 360, fps: 30, filesize: 9 * MB, has_audio: true},
      {id: 'x', height: null},
    ],
    audio: [
      {id: '140', abr: 128, ext: 'm4a', filesize: 10 * MB},
      {id: '251', abr: 160, ext: 'webm', filesize: 12 * MB},
      {id: 'muxed', abr: 96, filesize: 500 * MB, contains_video: true},
    ],
  };
  const options = videoQualityOptions(probe);
  assert.deepEqual(options.map((o) => o.value), [0, 4320, 2160, 1080, 720, 360]);
  assert.equal(options[0].label, 'En iyi (4320p60 · 8K)');
  // largest video at that height + best audio-only stream
  assert.equal(options[1].label, '4320p60 · 8K · ~1,1 GB');
  assert.equal(options[2].label, '2160p60 · 4K'); // size unknown → no size
  assert.equal(options[3].label, '1080p60 · Full HD · ~162 MB');
  assert.equal(options[4].label, '720p · HD · ~52,0 MB');
  assert.equal(options[5].label, '360p · ~9,0 MB'); // muxed stream: no audio added
  assert.equal(options[3].filesize, 162 * MB);
});

test('video options without a probe still offer "En iyi"', () => {
  assert.deepEqual(videoQualityOptions(null), [{value: 0, label: 'En iyi', quality: '', filesize: 0}]);
  assert.deepEqual(videoQualityOptions({video: [], audio: []}).map((o) => o.value), [0]);
});

test('heights above 8K are clamped to the contract maximum', () => {
  const options = videoQualityOptions({video: [{height: 17280}], audio: []});
  assert.equal(options[1].value, MAX_VIDEO_HEIGHT);
  const body = downloadBody({url: 'https://a.com/v', mode: 'media', media: {kind: 'video', video_height: 99999}});
  assert.equal(body.media.video_height, MAX_VIDEO_HEIGHT);
});

test('audio: no format or quality choices, always the best original stream', () => {
  assert.deepEqual(audioMedia(), {kind: 'audio', audio_format: 'auto', format_id: ''});
  assert.equal(audioSummary(null), AUDIO_LABEL);
  assert.equal(audioSummary({audio: [{filesize: 4 * MB}, {filesize: 9 * MB, contains_video: true}]}), `${AUDIO_LABEL} · ~4,0 MB`);
  // Even if something tries to pass a format, the body sends the best original.
  const body = downloadBody({
    url: 'https://a.com/watch',
    mode: 'media',
    media: {kind: 'audio', audio_format: 'mp3', format_id: '251', video_height: 720},
  });
  assert.deepEqual(body.media, {kind: 'audio', audio_format: 'auto', video_format: 'auto', video_height: 0, format_id: ''});
});
