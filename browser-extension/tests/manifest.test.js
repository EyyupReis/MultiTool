import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {existsSync, readFileSync, readdirSync} from 'node:fs';
import {dirname, join} from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const manifest = JSON.parse(readFileSync(join(ROOT, 'manifest.json'), 'utf8'));
const SOURCE_FILES = readdirSync(ROOT).filter((name) => /\.(js|html|css|json|md)$/.test(name));

test('manifest: MV3, version 3.3.2, contract permissions', () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, '3.3.2');
  assert.equal(manifest.name, 'MultiTool');
  assert.deepEqual(
    [...manifest.permissions].sort(),
    ['contextMenus', 'cookies', 'downloads', 'nativeMessaging', 'notifications', 'scripting', 'storage', 'webRequest'],
  );
  assert.deepEqual([...manifest.host_permissions].sort(), ['http://*/*', 'https://*/*']);
  assert.deepEqual(manifest.background, {service_worker: `sw-${manifest.version}.js`, type: 'module'});
  assert.match(manifest.content_security_policy.extension_pages, /connect-src http:\/\/127\.0\.0\.1:8765/);
  assert.deepEqual(Object.keys(manifest.icons), ['16', '32', '48', '128']);
  assert.ok(!manifest.externally_connectable, 'web pages must not be able to message the extension');
  assert.ok(!manifest.web_accessible_resources, 'no extension page is exposed to web pages');
  assert.ok(!manifest.permissions.includes('tabs'), 'host permissions are enough for tab URLs');
});

test('service worker entry carries the version (an unchanged name keeps the old worker running)', () => {
  const entries = readdirSync(ROOT).filter((name) => /^sw-.*\.js$/.test(name));
  assert.deepEqual(entries, [`sw-${manifest.version}.js`]);
  assert.match(readFileSync(join(ROOT, entries[0]), 'utf8'), /^import '\.\/background\.js';$/m);
});

test('overlay: the pointer is captured only once a drag begins (else clicks never reach the buttons)', () => {
  const source = readFileSync(join(ROOT, 'content.js'), 'utf8');
  const calls = [...source.matchAll(/setPointerCapture\(/g)];
  assert.equal(calls.length, 1);
  assert.ok(calls[0].index > source.indexOf('drag.moved = true;'));
  const down = source.slice(source.indexOf("addEventListener('pointerdown', (event) =>"), source.indexOf('const onMove ='));
  assert.ok(down.length > 0 && !down.includes('setPointerCapture('));
});

test('manifest key gives the fixed extension id', () => {
  const hash = createHash('sha256').update(Buffer.from(manifest.key, 'base64')).digest('hex').slice(0, 32);
  const id = [...hash].map((c) => String.fromCharCode(97 + parseInt(c, 16))).join('');
  assert.equal(id, 'lebhcafakliahpambbkdkdeocmjiehlk');
});

test('every file referenced by the manifest and popup exists', () => {
  const referenced = new Set([
    manifest.background.service_worker,
    manifest.action.default_popup,
    ...Object.values(manifest.icons),
    ...Object.values(manifest.action.default_icon),
    ...manifest.content_scripts.flatMap((script) => script.js),
    'popup.js',
    'popup.css',
    'icon.svg',
    'grabber.html',
    'grabber.js',
    'grabber.css',
    'grab.js',
  ]);
  for (const file of referenced) assert.ok(existsSync(join(ROOT, file)), file);
});

test('no token / pairing code anywhere in the extension', () => {
  const forbidden = /token|pairing|e[sş]le[sş]tir|X-MultiTool|X-Transkript|browser\/key|api\/browser/i;
  for (const file of SOURCE_FILES) {
    const text = readFileSync(join(ROOT, file), 'utf8');
    const match = forbidden.exec(text);
    assert.ok(!match, match && `${file}: "${text.slice(Math.max(0, match.index - 30), match.index + 30)}"`);
  }
});

test('every extension script passes node --check', () => {
  for (const file of SOURCE_FILES.filter((name) => name.endsWith('.js'))) {
    execFileSync(process.execPath, ['--check', join(ROOT, file)]);
  }
});

test('content script is a plain script (no ES module syntax) and uses a closed shadow root', () => {
  const content = readFileSync(join(ROOT, 'content.js'), 'utf8');
  assert.doesNotMatch(content, /^\s*(import|export)\s/m);
  assert.match(content, /attachShadow\(\{mode: 'closed'\}\)/);
  assert.doesNotMatch(content, /innerHTML/);
});

test('popup and grabber pages reference existing local assets only', () => {
  for (const page of ['popup.html', 'grabber.html']) {
    const html = readFileSync(join(ROOT, page), 'utf8');
    for (const [, ref] of html.matchAll(/(?:src|href)="([^"]+)"/g)) {
      assert.ok(!/^[a-z]+:/i.test(ref), `${page}: external reference ${ref}`);
      assert.ok(existsSync(join(ROOT, ref)), `${page}: ${ref}`);
    }
  }
  assert.match(readFileSync(join(ROOT, 'popup.html'), 'utf8'), /v3\.1\.0/);
});
