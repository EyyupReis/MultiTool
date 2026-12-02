/*
 * Toolbar popup: connection status, the two toggles, queue controls and
 * today's total, last 5 downloads (with a "Pencere" button each) and the
 * page link grabber.
 * Talks to the local API directly; the server trusts the fixed extension Origin.
 */

import {createApi} from './api.js';
import {
  STATUS_LABELS,
  basename,
  downloadList,
  downloadProgress,
  formatBytes,
  formatEta,
  formatSpeed,
  queueSummary,
  statsLine,
  urlFilename,
} from './core.js';

const api = createApi({chrome});
const $ = (id) => document.getElementById(id);

const ICONS = {
  pause: 'M9 5v14M15 5v14',
  resume: 'M7 5l12 7-12 7z',
  retry: 'M4 12a8 8 0 1 0 2.4-5.7M4 4v5h5',
  folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  window: 'M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM3 9h18',
};
const STATS_EVERY_MS = 10000;

const ACTIVE = new Set(['queued', 'probing', 'downloading', 'merging']);
const rows = new Map(); // id → {node, ...parts}
let online = null;
let settingsLoaded = false;
let polling = 0;
let statsAt = 0;

/* ------------------------------- helpers -------------------------------- */

function svgIcon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function notifySettingsChanged() {
  chrome.runtime.sendMessage({type: 'mt:settings-changed'}).catch(() => {});
}

/* -------------------------------- status -------------------------------- */

function setOnline(value) {
  online = value;
  const status = $('status');
  status.className = `status ${value ? 'online' : 'offline'}`;
  $('status-text').textContent = value ? 'Çalışıyor' : 'Kapalı';
  $('offline').hidden = value;
  $('queue').hidden = !value;
  const capture = $('capture');
  if (!value) {
    capture.disabled = true;
    capture.checked = false;
    $('capture-hint').textContent = 'MultiTool kapalıyken kullanılamaz';
    settingsLoaded = false;
  }
}

async function loadSettings() {
  try {
    const settings = await api.getSettings({maxAgeMs: 0});
    const capture = $('capture');
    capture.checked = settings?.capture?.enabled === true;
    capture.disabled = false;
    $('capture-hint').textContent = 'İndirmeler MultiTool ile bölünerek hızlanır';
    settingsLoaded = true;
  } catch {
    settingsLoaded = false;
  }
}

/* ------------------------------- downloads ------------------------------- */

function detailText(record) {
  const parts = [];
  const progress = downloadProgress(record);
  if (record.status === 'downloading' || record.status === 'paused') {
    if (progress !== null) parts.push(`%${Math.floor(progress * 100)}`);
    const done = formatBytes(record.downloaded_bytes);
    const total = formatBytes(record.total_bytes);
    if (done || total) parts.push(total ? `${done || '0 B'} / ${total}` : done);
  }
  if (record.status === 'downloading') {
    const speed = formatSpeed(record.speed_bps);
    if (speed) parts.push(speed);
    const eta = formatEta(record.eta_seconds);
    if (eta) parts.push(eta);
  }
  if (record.status === 'completed') {
    const total = formatBytes(record.total_bytes || record.downloaded_bytes);
    if (total) parts.push(total);
  }
  if (record.status === 'failed' && record.error) parts.push(String(record.error));
  if (!parts.length && record.message) parts.push(String(record.message));
  return parts.join(' · ');
}

const WINDOW_ACTION = {action: 'window', icon: 'window', label: 'Pencere'};

function actionsFor(record) {
  switch (record.status) {
    case 'queued':
    case 'probing':
    case 'downloading':
    case 'merging':
      return [{action: 'pause', icon: 'pause', label: 'Duraklat'}, WINDOW_ACTION];
    case 'paused':
      return [{action: 'resume', icon: 'resume', label: 'Devam et'}, WINDOW_ACTION];
    case 'failed':
      return [{action: 'retry', icon: 'retry', label: 'Yeniden dene'}, WINDOW_ACTION];
    case 'cancelled':
      return [{action: 'retry', icon: 'retry', label: 'Yeniden dene'}];
    case 'completed':
      return [{action: 'reveal', icon: 'folder', label: 'Klasörde göster'}, WINDOW_ACTION];
    default:
      return [];
  }
}

async function runAction(id, action, button) {
  button.disabled = true;
  try {
    if (action === 'window') await api.openWindow(id);
    else await api.downloadAction(id, action);
  } catch {
    /* the next refresh shows the real state */
  } finally {
    button.disabled = false;
    void refreshDownloads();
  }
}

function createRow(id) {
  const node = element('li', 'item');
  const top = element('div', 'item-top');
  const name = element('span', 'name');
  const buttons = element('div', 'buttons');
  top.append(name, buttons);
  const bar = element('div', 'bar');
  const fill = element('i');
  bar.append(fill);
  const meta = element('div', 'meta');
  const state = element('span', 'state');
  const detail = element('span', 'detail');
  meta.append(state, detail);
  node.append(top, bar, meta);
  const row = {node, name, buttons, bar, fill, state, detail, actionsKey: ''};
  rows.set(id, row);
  return row;
}

function updateRow(row, record) {
  const filename = record.filename || basename(record.saved_path) || urlFilename(record.url) || record.url;
  row.node.dataset.status = record.status;
  row.name.textContent = filename;
  row.name.title = filename;
  row.state.textContent = STATUS_LABELS[record.status] || record.status;
  const detail = detailText(record);
  row.detail.textContent = detail;
  row.detail.title = detail;

  const progress = downloadProgress(record);
  const indeterminate = progress === null && ACTIVE.has(record.status);
  row.bar.classList.toggle('indeterminate', indeterminate);
  row.fill.style.width = indeterminate ? '' : `${Math.round((progress ?? 0) * 100)}%`;

  const actions = actionsFor(record);
  const key = actions.map((item) => item.action).join(',');
  if (key !== row.actionsKey) {
    row.actionsKey = key;
    row.buttons.replaceChildren(
      ...actions.map(({action, icon, label}) => {
        const button = element('button', 'icon-btn');
        button.type = 'button';
        button.title = label;
        button.setAttribute('aria-label', label);
        button.append(svgIcon(icon));
        button.addEventListener('click', () => runAction(record.id, action, button));
        return button;
      }),
    );
  }
}

function renderDownloads(records) {
  const latest = records.slice(0, 5);
  const list = $('list');
  const keep = new Set(latest.map((record) => record.id));
  for (const [id, row] of rows) {
    if (!keep.has(id)) {
      row.node.remove();
      rows.delete(id);
    }
  }
  latest.forEach((record, index) => {
    const row = rows.get(record.id) || createRow(record.id);
    updateRow(row, record);
    if (list.children[index] !== row.node) list.insertBefore(row.node, list.children[index] || null);
  });
  $('empty').hidden = latest.length > 0;
}

function renderQueue(records) {
  const summary = queueSummary(records);
  $('queue-text').textContent = summary.text;
  $('queue-start').disabled = summary.waiting === 0;
  $('queue-stop').disabled = summary.running === 0;
}

async function refreshDownloads() {
  try {
    const records = downloadList(await api.listDownloads());
    renderDownloads(records);
    renderQueue(records);
    return true;
  } catch {
    return false;
  }
}

async function refreshStats(force = false) {
  if (!force && Date.now() - statsAt < STATS_EVERY_MS) return;
  statsAt = Date.now();
  try {
    $('stats').textContent = statsLine(await api.stats());
  } catch {
    $('stats').textContent = '';
  }
}

/* -------------------------------- polling -------------------------------- */

async function refresh() {
  const running = await api.isRunning();
  if (running !== online) setOnline(running);
  if (running) {
    if (!settingsLoaded) await loadSettings();
    await refreshDownloads();
    void refreshStats();
  } else if (!rows.size) {
    $('empty').hidden = false;
  }
}

function schedule() {
  clearTimeout(polling);
  polling = setTimeout(async () => {
    await refresh();
    schedule();
  }, online ? 1000 : 3000);
}

/* -------------------------------- events -------------------------------- */

$('launch').addEventListener('click', async () => {
  const button = $('launch');
  const error = $('launch-error');
  button.disabled = true;
  button.textContent = 'Başlatılıyor…';
  error.hidden = true;
  try {
    await api.launch();
    await refresh();
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    button.disabled = false;
    button.textContent = 'Başlat';
  }
});

$('overlay').addEventListener('change', async (event) => {
  await chrome.storage.local.set({overlayEnabled: event.target.checked});
});

$('capture').addEventListener('change', async (event) => {
  const input = event.target;
  const wanted = input.checked;
  input.disabled = true;
  try {
    const settings = await api.putSettings({capture: {enabled: wanted}});
    input.checked = settings?.capture?.enabled === true;
    notifySettingsChanged();
  } catch {
    input.checked = !wanted;
    $('capture-hint').textContent = 'Ayar kaydedilemedi; MultiTool çalışıyor mu?';
  } finally {
    input.disabled = online !== true;
  }
});

$('open-app').addEventListener('click', async () => {
  const button = $('open-app');
  button.disabled = true;
  button.textContent = online ? 'Açılıyor…' : 'Başlatılıyor…';
  try {
    await api.openApp({view: 'downloads'});
    window.close();
  } catch (failure) {
    $('launch-error').textContent = failure.message;
    $('launch-error').hidden = false;
    $('offline').hidden = false;
  } finally {
    button.disabled = false;
    button.textContent = 'Uygulamayı aç';
  }
});

async function queueCommand(button, command) {
  button.disabled = true;
  try {
    await (command === 'start' ? api.startQueue() : api.stopQueue());
  } catch (failure) {
    showFooterError(failure.message);
  } finally {
    await refreshDownloads();
  }
}

$('queue-start').addEventListener('click', (event) => queueCommand(event.currentTarget, 'start'));
$('queue-stop').addEventListener('click', (event) => queueCommand(event.currentTarget, 'stop'));

function showFooterError(message) {
  const error = $('footer-error');
  error.textContent = message;
  error.hidden = !message;
}

$('grab').addEventListener('click', async () => {
  const button = $('grab');
  button.disabled = true;
  showFooterError('');
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab || !/^https?:/i.test(tab.url || '')) throw new Error('Bu sekmede bağlantı toplanamaz.');
    const reply = await chrome.runtime.sendMessage({type: 'mt:grab-links', tabId: tab.id});
    if (!reply || reply.error) throw new Error(reply?.error || 'Bağlantılar toplanamadı.');
    window.close();
  } catch (failure) {
    showFooterError(failure.message);
  } finally {
    button.disabled = false;
  }
});

/* --------------------------------- init --------------------------------- */

$('version').textContent = `v${chrome.runtime.getManifest().version}`;
chrome.storage.local.get('overlayEnabled').then((stored) => {
  $('overlay').checked = stored?.overlayEnabled !== false;
});
void refresh().finally(schedule);
