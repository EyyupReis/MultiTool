// Playlist / channel dialog: every video of a YouTube playlist or channel, with the outputs
// chosen once for all of them — video (any quality up to 8K), audio, transcript (captions,
// Whisper when none). Items are queued with POST /api/downloads/collection and run
// max_concurrent at a time, each with the fast parallel stream download.

import { post } from '../api.js';
import { byId, h, setHidden, setText } from '../dom.js';
import { formatDuration } from '../format.js';
import {
  LIST_KIND_LABELS, channelTab, filterEntries, listKind, outputsSummary, selectionSummary, waitingText,
} from '../logic/media.js';
import { submitCollections } from '../collections.js';
import { diskState, estimateSize, sizeSummary, takesSeconds } from '../logic/group.js';
import { VIDEO_FORMATS, VIDEO_HEIGHTS } from '../logic/settings.js';
import { state, updateSettings } from '../state.js';
import { closeOnBackdrop } from './dialogs.js';
import { folderRow } from './folder-picker.js';
import { segmented } from './segmented.js';
import { toast, toastError } from './toast.js';

const el = id => byId(id);
let wired = false;
let tabs = null;
let folder = null;
let ctx = null;     // {url, kind, data, selected:Set, controller}
let handlers = {};
let ticker = 0;
let searchTimer = 0;
let pending = [];           // [entry, number] rows not drawn yet
const FIRST_PAGE = 300;
const ROWS_STEP = 150;      // rows drawn at a time: long channels scroll smoothly
const MAX_ENTRIES = 10000;

function wire() {
  wired = true;
  const dialog = el('list-dialog');
  tabs = segmented(el('ld-tabs'), { onChange: () => load() });
  folder = folderRow({ row: el('ld-folder-row'), path: el('ld-folder-path'), input: el('ld-folder-input'),
    change: el('ld-folder-change') });
  el('ld-quality').replaceChildren(...VIDEO_HEIGHTS.map(o => h('option', { value: String(o.id), text: o.label })));
  el('ld-format').replaceChildren(...VIDEO_FORMATS.map(o => h('option', { value: o.id, text: o.label })));
  el('ld-close').addEventListener('click', () => dialog.close());
  el('ld-cancel').addEventListener('click', () => dialog.close());
  el('ld-queue').addEventListener('click', () => submit(false));
  el('ld-form').addEventListener('submit', event => {
    event.preventDefault();
    submit(true);
  });
  el('ld-search').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(renderList, 120);
  });
  el('ld-list').addEventListener('scroll', () => {
    const box = el('ld-list');
    if (box.scrollTop + box.clientHeight > box.scrollHeight - 600) drawMore();
  }, { passive: true });
  // Clicking anywhere on a row toggles its checkbox.
  el('ld-list').addEventListener('click', event => {
    const row = event.target.closest('.ld-item');
    if (!row || event.target.closest('input, label')) return;
    const input = row.querySelector('input');
    input.checked = !input.checked;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  el('ld-all').addEventListener('change', () => {
    if (!ctx?.data) return;
    for (const entry of filterEntries(ctx.data.entries, el('ld-search').value)) {
      if (el('ld-all').checked) ctx.selected.add(entry.url);
      else ctx.selected.delete(entry.url);
    }
    renderList();
  });
  el('ld-list').addEventListener('change', event => {
    const input = event.target.closest('input[type="checkbox"]');
    if (!input || !ctx) return;
    if (input.checked) ctx.selected.add(input.value);
    else ctx.selected.delete(input.value);
    renderCount();
  });
  for (const id of ['ld-video', 'ld-audio', 'ld-transcript', 'ld-whisper', 'ld-quality']) {
    el(id).addEventListener('change', renderOutputs);
  }
  dialog.addEventListener('close', () => {
    ctx?.controller.abort();
    ctx = null;
    clearInterval(ticker);
    clearTimeout(searchTimer);
    pending = [];
    el('ld-list').replaceChildren();
  });
  closeOnBackdrop(dialog);
}

function show(name) {
  setHidden(el('ld-loading'), name !== 'loading');
  setHidden(el('ld-error'), name !== 'error');
  setHidden(el('ld-content'), name !== 'content');
  const ready = name === 'content';
  el('ld-submit').disabled = !ready;
  el('ld-queue').disabled = !ready;
  if (name !== 'loading') clearInterval(ticker);
}

/** Open for a playlist / channel URL. handlers.onCreated(record) refreshes the list view. */
export function openListDialog(url, { onCreated } = {}) {
  if (!wired) wire();
  handlers = { onCreated: onCreated || (() => {}) };
  ctx?.controller.abort();
  const kind = listKind(url) || 'playlist';
  ctx = { url, kind, data: null, selected: new Set(), controller: new AbortController() };
  setText(el('ld-title'), LIST_KIND_LABELS[kind] || 'Liste');
  setText(el('ld-sub'), url);
  setHidden(el('ld-tabs'), kind !== 'channel');
  tabs.set(kind === 'channel' ? channelTab(url) : 'all');
  const defaults = state.settings.download;
  el('ld-video').checked = true;
  el('ld-audio').checked = Boolean(defaults.save_audio_too);
  el('ld-transcript').checked = Boolean(defaults.save_transcript);
  el('ld-whisper').checked = false;   // Whisper on hundreds of videos is slow: opt in per list
  el('ld-quality').value = String(defaults.video_height || 0);
  if (!el('ld-quality').value) el('ld-quality').value = '0';
  el('ld-format').value = VIDEO_FORMATS.some(f => f.id === defaults.video_format) ? defaults.video_format : 'mp4';
  el('ld-subfolder').checked = defaults.list_subfolder !== false;
  el('ld-numbered').checked = defaults.list_numbered !== false;
  el('ld-search').value = '';
  folder.reset();
  renderOutputs();
  const dialog = el('list-dialog');
  if (!dialog.open) dialog.showModal();
  load();
}

async function load() {
  const session = ctx;
  if (!session) return;
  session.controller.abort();
  session.controller = new AbortController();
  show('loading');
  const started = Date.now();
  const base = session.kind === 'channel' ? 'Kanal videoları okunuyor…' : 'Liste okunuyor…';
  setText(el('ld-loading-text'), base);
  clearInterval(ticker);
  ticker = setInterval(() => setText(el('ld-loading-text'), waitingText(base, started)), 500);
  try {
    // Big channels: show the first page at once, then load everything in the background.
    const tab = tabs.value || 'all';
    const data = await post('/api/media/list', { url: session.url, tab, limit: FIRST_PAGE },
      { signal: session.controller.signal });
    if (ctx !== session) return;
    session.data = data;
    session.selected = new Set(data.entries.map(entry => entry.url));
    session.partial = data.count >= FIRST_PAGE;
    setText(el('ld-title'), data.title || LIST_KIND_LABELS[session.kind]);
    renderSubtitle();
    el('ld-all').checked = true;
    renderList();
    show('content');
    if (!data.entries.length) setText(el('ld-count'), 'Bu bölümde video yok.');
    session.rest = session.partial ? loadRest(session, tab, session.controller.signal) : null;
  } catch (error) {
    if (ctx !== session || error?.name === 'AbortError') return;
    setText(el('ld-error-text'), error.message || 'Liste okunamadı.');
    show('error');
  }
}

const noun = () => (ctx?.data?.kind === 'playlists' ? 'oynatma listesi' : 'video');

function renderSubtitle() {
  const data = ctx?.data;
  if (!data) return;
  const count = ctx.partial ? `${data.count}+ ${noun()} · tamamı yükleniyor…` : `${data.count} ${noun()}`;
  setText(el('ld-sub'), [LIST_KIND_LABELS[data.kind] || 'Liste', data.uploader, count].filter(Boolean).join(' · '));
}

/** Resolves true once the whole list is known. */
async function loadRest(session, tab, signal) {
  try {
    const full = await post('/api/media/list', { url: session.url, tab, limit: MAX_ENTRIES }, { signal });
    if (ctx !== session || !session.data || signal.aborted) return false;
    const known = new Set(session.data.entries.map(entry => entry.url));
    // New videos join the selection unless the user unticked "Tümünü seç".
    if (el('ld-all').checked) for (const entry of full.entries) if (!known.has(entry.url)) session.selected.add(entry.url);
    session.data = full;
    session.partial = false;
    renderSubtitle();
    renderList();
    return true;
  } catch (error) {
    if (ctx !== session || signal.aborted || error?.name === 'AbortError') return false;
    session.partial = false;
    renderSubtitle();
    toast(`Listenin tamamı okunamadı; ilk ${session.data.count} video gösteriliyor.`, { type: 'info' });
    return false;
  }
}

function renderList() {
  if (!ctx?.data) return;
  const entries = filterEntries(ctx.data.entries, el('ld-search').value);
  const index = new Map(ctx.data.entries.map((entry, position) => [entry.url, position + 1]));
  pending = entries.map(entry => [entry, index.get(entry.url)]);
  el('ld-list').replaceChildren(...(pending.length ? [] : [h('li', { class: 'ld-empty', text: 'Aramaya uyan video yok.' })]));
  drawMore();
  renderCount();
}

function drawMore() {
  if (!ctx || !pending.length) return;
  el('ld-list').append(...pending.splice(0, ROWS_STEP).map(([entry, number]) => h('li', { class: 'ld-item' },
    h('label', { class: 'sr-only', for: `ld-${number}`, text: entry.title }),
    h('input', { type: 'checkbox', id: `ld-${number}`, value: entry.url, checked: ctx.selected.has(entry.url) }),
    h('span', { class: 'ld-index', text: String(number) }),
    entry.thumbnail
      ? h('img', { class: 'ld-thumb', src: entry.thumbnail, alt: '', loading: 'lazy', referrerpolicy: 'no-referrer' })
      : h('span', { class: 'ld-thumb' }),
    h('span', { class: 'ld-title', text: entry.title, title: entry.title }),
    h('span', { class: 'ld-duration', text: entry.live ? 'Canlı' : formatDuration(entry.duration) || '' }))));
}

function renderCount() {
  if (!ctx?.data) return;
  setText(el('ld-count'), selectionSummary(ctx.data.entries, ctx.selected, noun()));
  renderSize();
  const count = ctx.selected.size;
  setText(el('ld-submit-label'), count ? (noun() === 'video' ? `${count} videoyu indir` : `${count} listeyi indir`) : 'İndir');
  const ready = count > 0 && anyOutput();
  el('ld-submit').disabled = !ready;
  el('ld-queue').disabled = !ready;
}

/** About how much disk space the ticked videos will take with the chosen outputs. */
function renderSize() {
  const node = el('ld-size');
  const data = ctx?.data;
  const size = data && data.kind !== 'playlists' ? estimateSize(data.entries, ctx.selected, data.rates, {
    video: el('ld-video').checked, audio: el('ld-audio').checked, transcript: el('ld-transcript').checked,
    height: Number(el('ld-quality').value) || 0 }) : null;
  const pace = data?.entries.length ? (data.pace_seconds || 0) * ctx.selected.size / data.entries.length : 0;
  const text = size ? sizeSummary(size, data.free_bytes, takesSeconds(size, data.speed_bps, pace)) : '';
  const disk = text ? diskState(size, data.free_bytes) : '';
  setText(node, text + (disk === 'full' ? ' — diskte yer yok!' : disk === 'tight' ? ' — diske sığmayabilir' : ''));
  node.dataset.disk = disk;
  setHidden(node, !text);
}

function anyOutput() {
  return el('ld-video').checked || el('ld-audio').checked || el('ld-transcript').checked;
}

function renderOutputs() {
  const video = el('ld-video').checked;
  setHidden(el('ld-video-options'), !video);
  setHidden(el('ld-whisper-row'), !el('ld-transcript').checked);
  const summary = outputsSummary({ video, audio: el('ld-audio').checked, transcript: el('ld-transcript').checked,
    height: Number(el('ld-quality').value) || 0 });
  renderSize();
  setText(el('ld-summary'), summary || 'En az birini seç: video, ses ya da transkript.');
  renderCount();
}

async function submit(start) {
  const session = ctx;
  if (!session?.data || !session.selected.size || !anyOutput()) return;
  if (!(await folder.ask('Liste nereye kaydedilsin?'))) return;
  if (ctx !== session) return;
  if (session.partial && session.rest && el('ld-all').checked) {
    // "All" means all: never queue only the first page of a list that is still loading.
    el('ld-submit').disabled = true;
    el('ld-queue').disabled = true;
    setText(el('ld-submit-label'), 'Listenin tamamı okunuyor…');
    const complete = await session.rest;
    if (ctx !== session) return;
    if (!complete) {        // the toast explained it; pressing again takes the videos shown
      renderCount();
      return;
    }
  }
  const height = Number(el('ld-quality').value) || 0;
  const options = {
    targetDir: folder.value(), subfolder: el('ld-subfolder').checked, numbered: el('ld-numbered').checked,
    video: el('ld-video').checked, audio: el('ld-audio').checked, transcript: el('ld-transcript').checked,
    whisper: el('ld-whisper').checked, height, videoFormat: el('ld-format').value, start,
  };
  updateSettings({ download: { video_height: height, video_format: el('ld-format').value,
    save_transcript: el('ld-transcript').checked, save_audio_too: el('ld-audio').checked } });
  el('ld-submit').disabled = true;
  el('ld-queue').disabled = true;
  try {
    const result = await submitCollections(post, session.data, session.selected, options,
      (step, all) => setText(el('ld-submit-label'), `Liste ${step}/${all} okunuyor…`));
    if (ctx === session) el('list-dialog').close();
    if (result.failed.length) toast(`Okunamayan liste: ${result.failed.join(', ')}`, { type: 'error' });
    const skipped = result.skipped ? ` (${result.skipped} tanesi daha önce indirilmiş, atlandı)` : '';
    const duplicates = result.duplicates ? ` (${result.duplicates} tanesi zaten listedeydi)` : '';
    toast(`${result.created} video ${start ? 'indirmeye' : 'kuyruğa'} alındı${duplicates}${skipped}. Klasör: ${result.folder}`,
      { type: 'success' });
    if (result.records?.[0]) handlers.onCreated(result.records[0]);
  } catch (error) {
    toastError(error);
    renderCount();
  }
}
