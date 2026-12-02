import assert from 'node:assert/strict';
import {test} from 'node:test';

import {knownSize, shouldCapture} from '../capture.js';
import {SETTINGS} from './fake-chrome.js';

const MB = 1024 * 1024;
const item = (overrides = {}) => ({
  id: 1,
  url: 'https://cdn.example.com/files/archive.zip',
  finalUrl: 'https://cdn.example.com/files/archive.zip',
  referrer: 'https://example.com/downloads',
  filename: '',
  mime: 'application/zip',
  totalBytes: 50 * MB,
  fileSize: 50 * MB,
  state: 'in_progress',
  incognito: false,
  ...overrides,
});
const settings = (capture = {}) => ({...SETTINGS, capture: {...SETTINGS.capture, ...capture}});

test('captures a normal large http(s) download', () => {
  assert.deepEqual(shouldCapture(item(), settings()), {capture: true, reason: 'ok'});
  assert.equal(shouldCapture(item({url: 'http://example.com/a.iso', finalUrl: ''}), settings()).capture, true);
});

test('respects capture.enabled and missing settings', () => {
  assert.equal(shouldCapture(item(), settings({enabled: false})).reason, 'disabled');
  assert.equal(shouldCapture(item(), null).reason, 'disabled');
  assert.equal(shouldCapture(item(), {}).reason, 'disabled');
});

test('never captures blob:, data:, file: or non-http URLs', () => {
  for (const url of ['blob:https://example.com/123', 'data:text/plain,hi', 'file:///tmp/x.zip', 'ftp://example.com/x.zip']) {
    assert.equal(shouldCapture(item({url, finalUrl: url}), settings()).capture, false, url);
  }
});

test('never captures 127.0.0.1 / localhost (MultiTool itself)', () => {
  for (const url of [
    'http://127.0.0.1:8765/api/downloads/1/file',
    'http://localhost:8765/x.zip',
    'http://[::1]/x.zip',
    'http://app.localhost/x.zip',
  ]) {
    assert.equal(shouldCapture(item({url, finalUrl: url}), settings()).reason, 'local', url);
  }
});

test('skips configured extensions (from filename or URL)', () => {
  assert.equal(
    shouldCapture(item({finalUrl: 'https://example.com/page.php', url: 'https://example.com/page.php'}), settings()).reason,
    'extension-skipped',
  );
  assert.equal(shouldCapture(item({filename: '/home/u/Downloads/notes.TXT'}), settings()).reason, 'extension-skipped');
  assert.equal(shouldCapture(item({filename: 'C:\\Users\\u\\data.json'}), settings()).reason, 'extension-skipped');
  assert.equal(shouldCapture(item(), settings({skip_extensions: ['.zip']})).reason, 'extension-skipped');
});

test('skips html documents by MIME type', () => {
  assert.equal(shouldCapture(item({mime: 'text/html; charset=utf-8'}), settings()).reason, 'html');
});

test('size rule: known small sizes stay in browser, unknown sizes are captured', () => {
  assert.equal(shouldCapture(item({totalBytes: 200 * 1024, fileSize: 200 * 1024}), settings()).reason, 'small');
  assert.equal(shouldCapture(item({totalBytes: 2 * MB, fileSize: 0}), settings({min_size_mb: 5})).reason, 'small');
  assert.equal(shouldCapture(item({totalBytes: 0, fileSize: -1}), settings()).capture, true);
  assert.equal(shouldCapture(item({totalBytes: 1 * MB}), settings({min_size_mb: 1})).capture, true);
  assert.equal(shouldCapture(item({totalBytes: 10}), settings({min_size_mb: 0})).capture, true);
});

test('skips downloads started by extensions, incognito and finished items', () => {
  assert.equal(shouldCapture(item({byExtensionId: 'abc'}), settings()).reason, 'extension');
  assert.equal(shouldCapture(item({incognito: true}), settings()).reason, 'incognito');
  assert.equal(shouldCapture(item({state: 'complete'}), settings()).reason, 'state');
});

test('skips URLs the user wants in the browser (Alt+click set)', () => {
  const skipUrls = new Set(['https://cdn.example.com/files/archive.zip']);
  assert.equal(shouldCapture(item(), settings(), {skipUrls}).reason, 'skipped');
  const redirected = item({url: 'https://cdn.example.com/files/archive.zip', finalUrl: 'https://mirror.example.com/a.zip'});
  assert.equal(shouldCapture(redirected, settings(), {skipUrls}).reason, 'skipped');
});

test('knownSize prefers totalBytes, then fileSize, else null', () => {
  assert.equal(knownSize({totalBytes: 5, fileSize: 9}), 5);
  assert.equal(knownSize({totalBytes: 0, fileSize: 9}), 9);
  assert.equal(knownSize({totalBytes: -1, fileSize: 0}), null);
});
