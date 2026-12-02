// "İndirme seçenekleri" modal: probes the URL, then offers direct-file or media options.
// Video: every real height the source has (up to 8K), best first. Audio: one "best" choice.
// Transcript: only the source captions (.srt + .txt), Whisper when there are none.
// "Ayrıca kaydet": transcript and / or the audio as its own file next to the video.
// "Kaydedilecek yer": nothing is downloaded before the folder is known; with
// settings.download.ask_folder the native folder chooser opens first ("Şimdi indir").
// Probes are started as soon as a link is pasted (prefetchProbe) and shared, so the dialog
// usually opens with the qualities already known.

import { post } from '../api.js';
import { byId, h, setHidden, setIcon, setText } from '../dom.js';
import { formatBytes, formatDuration } from '../format.js';
import {
  bestAudioDetail, categoryFromName, defaultQualityKey, videoQualityOptions,
} from '../logic/downloads.js';
import { captionNote, mediaChoice, waitingText } from '../logic/media.js';
import { VIDEO_FORMATS, clampInt } from '../logic/settings.js';
import { state, updateSettings } from '../state.js';
import { closeOnBackdrop } from './dialogs.js';
import { folderRow } from './folder-picker.js';
import { openListDialog } from './list-dialog.js';
import { segmented } from './segmented.js';
import { toast, toastError } from './toast.js';

let ctx = null;          // current session {url, probe, mode, controller, options}
let kindControl = null;
let folder = null;
let handlers = {};
let ticker = 0;

const PROBE_TTL = 10 * 60 * 1000;
const probes = new Map(); // url → {promise, at}

const el = id => byId(id);

/** Start (or reuse) the probe of a URL; the server caches the page info as well. */
export function prefetchProbe(url) {
  const now = Date.now();
  for (const [key, entry] of probes) if (now - entry.at > PROBE_TTL) probes.delete(key);
  let entry = probes.get(url);
  if (!entry) {
    entry = { at: now, promise: post('/api/media/probe', { url, page_url: '', headers: {} }) };
    entry.promise.catch(() => probes.delete(url));
    probes.set(url, entry);
  }
  return entry.promise;
}

function wire() {
  const dialog = el('download-dialog');
  kindControl = segmented(el('dd-kind'), { onChange: () => renderMedia() });
  folder = folderRow({ row: el('dd-folder-row'), path: el('dd-folder-path'), input: el('dd-folder-input'),
    change: el('dd-folder-change') });
  el('dd-close').addEventListener('click', () => dialog.close());
  el('dd-cancel').addEventListener('click', () => dialog.close());
  el('dd-queue').addEventListener('click', () => submit(false));
  el('dd-form').addEventListener('submit', event => {
    event.preventDefault();
    submit(true);
  });
  el('dd-connections').addEventListener('input', () => {
    setText(el('dd-connections-out'), el('dd-connections').value);
    renderAdvancedSummary();
  });
  for (const id of ['dd-limit', 'dd-user', 'dd-media-name']) el(id).addEventListener('input', renderAdvancedSummary);
  el('dd-quality').addEventListener('change', () => updateNote());
  el('dd-format').addEventListener('change', () => updateNote());
  for (const id of ['dd-subs', 'dd-also-audio', 'dd-whisper']) el(id).addEventListener('change', () => renderExtras());
  el('dd-playlist-open').addEventListener('click', () => {
    const list = ctx?.probe?.playlist_url;
    if (!list) return;
    dialog.close();
    openListDialog(list, handlers);
  });
  dialog.addEventListener('close', () => {
    ctx?.controller.abort();
    ctx = null;
    clearInterval(ticker);
    el('dd-pass').value = '';   // never keep a password around
  });
  closeOnBackdrop(dialog);
}

function showState(name) {
  setHidden(el('dd-loading'), name !== 'loading');
  setHidden(el('dd-error'), name !== 'error');
  setHidden(el('dd-direct'), name !== 'direct');
  setHidden(el('dd-media'), name !== 'media');
  setHidden(el('dd-advanced'), name === 'loading');
  setHidden(el('dd-name-field'), name !== 'media');
  setHidden(el('dd-folder-row'), name === 'loading');
  setText(el('dd-submit-label'), name === 'error' ? 'Yine de indir' : 'Şimdi indir');
  el('dd-submit').disabled = name === 'loading';
  el('dd-queue').disabled = name === 'loading';
  if (name !== 'loading') clearInterval(ticker);
}

function hostOf(url) {
  try { return new URL(url).hostname; } catch { return url; }
}

function resetAdvanced() {
  const defaults = state.settings.download;
  el('dd-advanced').open = false;
  el('dd-connections').value = String(defaults.connections || 8);
  setText(el('dd-connections-out'), el('dd-connections').value);
  el('dd-limit').value = '';
  el('dd-user').value = '';
  el('dd-pass').value = '';
  el('dd-media-name').value = '';
  el('dd-media-name').placeholder = '';
  renderAdvancedSummary();
}

/** Collapsed "Gelişmiş" shows what differs from the defaults, so nothing is hidden by surprise. */
function renderAdvancedSummary() {
  const parts = [];
  const connections = Number(el('dd-connections').value);
  if (connections !== Number(state.settings.download.connections || 8)) parts.push(`${connections} bağlantı`);
  const limit = clampInt(el('dd-limit').value, 0, 10000000, 0);
  if (limit > 0) parts.push(`≤ ${limit} KB/sn`);
  if (el('dd-user').value.trim()) parts.push('kimlik doğrulamalı');
  if (ctx?.mode === 'media' && el('dd-media-name').value.trim()) parts.push('özel ad');
  setText(el('dd-adv-summary'), parts.join(' · '));
}

/**
 * Open the dialog for a URL.
 * handlers: onCreated(record) after a new record, onDuplicate(record) when it already exists.
 */
export async function openDownloadDialog(url, { onCreated, onDuplicate } = {}) {
  if (!kindControl) wire();
  handlers = { onCreated: onCreated || (() => {}), onDuplicate: onDuplicate || (() => {}) };
  const dialog = el('download-dialog');
  ctx?.controller.abort();
  ctx = { url, probe: null, mode: null, options: [], controller: new AbortController() };
  const session = ctx;
  setText(el('dd-title'), 'İndirme seçenekleri');
  setText(el('dd-sub'), hostOf(url));
  resetAdvanced();
  folder.reset();
  showState('loading');
  const started = Date.now();
  setText(el('dd-loading-text'), 'Bağlantı inceleniyor…');
  clearInterval(ticker);
  ticker = setInterval(() => setText(el('dd-loading-text'), waitingText('Bağlantı inceleniyor…', started)), 500);
  if (!dialog.open) dialog.showModal();
  el('dd-cancel').focus();
  try {
    const probe = await prefetchProbe(url);
    if (ctx !== session) return;
    session.probe = probe || {};
    if (session.probe.is_list) {
      dialog.close();
      openListDialog(session.probe.list_url || url, handlers);
      return;
    }
    if (session.probe.direct) showDirect(session.probe);
    else showMediaOptions(session.probe);
  } catch (error) {
    if (ctx !== session || error?.name === 'AbortError') return;
    session.mode = 'auto';
    setText(el('dd-error-text'), `${error.message} İstersen bağlantıyı varsayılan ayarlarla yine de indirebilirsin.`);
    showState('error');
    el('dd-submit').focus();
  }
}

export function isDownloadDialogOpen() {
  return el('download-dialog').open;
}

function showDirect(probe) {
  ctx.mode = 'file';
  const name = probe.filename || hostOf(ctx.url);
  setText(el('dd-title'), 'Dosya indir');
  setText(el('dd-sub'), hostOf(ctx.url));
  el('dd-filename').value = name;
  setText(el('dd-size'), formatBytes(probe.filesize, 'Bilinmiyor'));
  const category = categoryFromName(name);
  el('dd-direct-icon').dataset.category = category;
  setIcon(el('dd-direct-icon').querySelector('svg'), category);
  showState('direct');
  el('dd-filename').focus();
  el('dd-filename').select();
}

function showMediaOptions(probe) {
  ctx.mode = 'media';
  setText(el('dd-title'), probe.thumbnail ? 'İndirme seçenekleri' : (probe.title || 'Medya indir'));
  setText(el('dd-sub'), [hostOf(ctx.url), probe.uploader, formatDuration(probe.duration)].filter(Boolean).join(' · '));
  el('dd-media-name').placeholder = probe.title || 'Sayfa başlığı';
  const thumb = el('dd-thumb');
  if (probe.thumbnail) {
    thumb.src = probe.thumbnail;
    setText(el('dd-hero-title'), probe.title || '');
    setText(el('dd-hero-meta'), [probe.uploader, formatDuration(probe.duration)].filter(Boolean).join(' · '));
  } else {
    thumb.removeAttribute('src');
  }
  setHidden(el('dd-hero'), !probe.thumbnail);
  setHidden(el('dd-playlist'), !probe.playlist_url);
  const defaults = state.settings.download;
  const hasVideo = (probe.video || []).length > 0;
  const kind = defaults.media_kind === 'audio' || (!hasVideo && (probe.audio || []).length) ? 'audio' : 'video';
  kindControl.set(kind);
  el('dd-kind').querySelector('[data-value="video"]').disabled = !hasVideo && (probe.audio || []).length > 0;
  el('dd-subs').checked = Boolean(defaults.save_transcript);
  el('dd-also-audio').checked = Boolean(defaults.save_audio_too);
  el('dd-whisper').checked = defaults.whisper_fallback !== false;
  ctx.options = videoQualityOptions(probe);
  const formats = VIDEO_FORMATS;
  el('dd-format').replaceChildren(...formats.map(option => h('option', { value: option.id, text: option.label })));
  el('dd-format').value = formats.some(f => f.id === defaults.video_format) ? defaults.video_format : 'auto';
  renderQualities();
  renderMedia();
  showState('media');
  el('dd-kind').querySelector('[aria-checked="true"]')?.focus();
}

function renderQualities() {
  const options = ctx.options;
  const selected = defaultQualityKey(options, state.settings.download.video_height);
  el('dd-quality').replaceChildren(...options.map(option => h('label', { class: `quality-item${option.key === 'best' ? ' quality-best' : ''}` },
    h('input', { type: 'radio', name: 'dd-quality', value: option.key, checked: option.key === selected }),
    h('span', { class: 'quality-label', text: option.label }),
    h('span', { class: 'quality-detail', text: option.detail }),
    h('span', { class: 'quality-size', text: option.size || '' }))));
  const count = options.length - 1;
  setText(el('dd-quality-count'), count > 0 ? `${count} seçenek` : '');
}

function renderMedia() {
  if (!ctx?.probe) return;
  const kind = kindControl.value;
  setHidden(el('dd-video'), kind !== 'video');
  setHidden(el('dd-format-field'), kind !== 'video');
  setHidden(el('dd-audio'), kind !== 'audio');
  setHidden(el('dd-transcript-card'), kind !== 'transcript');
  setHidden(el('dd-also-audio-card'), kind !== 'video');
  setHidden(el('dd-subs-card'), kind === 'transcript');
  setText(el('dd-audio-detail'), bestAudioDetail(ctx.probe) || 'Kaynaktaki en yüksek kaliteli ses akışı olduğu gibi kaydedilir.');
  renderExtras();
  updateNote();
}

function renderExtras() {
  if (!ctx?.probe) return;
  const kind = kindControl.value;
  const wantsTranscript = kind === 'transcript' || el('dd-subs').checked;
  const note = captionNote(ctx.probe, el('dd-whisper').checked);
  setText(el('dd-subs-note'), ctx.probe.has_captions ? 'Kaynağın altyazısından · .srt + .txt' : 'Altyazı yok · Whisper ile');
  setText(el('dd-transcript-detail'), note);
  setHidden(el('dd-whisper-row'), !wantsTranscript || ctx.probe.has_captions);
  setHidden(el('dd-extras'), kind === 'transcript' && ctx.probe.has_captions);
}

function selectedQuality() {
  const key = el('dd-quality').querySelector('input:checked')?.value;
  return ctx?.options?.find(option => option.key === key) || ctx?.options?.[0];
}

function updateNote() {
  if (!ctx?.probe) return;
  let note = '';
  const kind = kindControl.value;
  if (kind === 'audio') {
    note = 'Biçim ya da bit hızı seçmen gerekmez: dosya kaynaktaki biçimiyle (çoğunlukla Opus veya M4A) kaydedilir.';
  } else if (kind === 'transcript') {
    note = '';
  } else {
    const format = el('dd-format').value;
    const quality = selectedQuality();
    note = format === 'auto'
      ? 'Görüntü ve ses ayrı ayrı, çok bağlantıyla aynı anda indirilir; sonra yeniden kodlamadan birleştirilir.'
      : `${format.toUpperCase()} bir kapsayıcıdır; çözünürlüğü seçtiğin kalite belirler. Görüntü ve ses aynı anda, çok bağlantıyla iner.`;
    if (quality?.height >= 2160) note = `${note} 4K ve üzeri çoğunlukla VP9/AV1 kodlanır; seçilen kap taşıyamazsa MKV’ye düşülür.`;
    if (quality?.size) note = `${note} Boyut tahminidir.`;
  }
  if (ctx.probe.source_note) note = `${note} ${ctx.probe.source_note}`;
  setText(el('dd-note'), note.trim());
  setHidden(el('dd-note'), !note.trim());
}

function advancedFields(body) {
  body.connections = Number(el('dd-connections').value) || null;
  const limit = clampInt(el('dd-limit').value, 0, 10000000, 0);
  if (limit > 0) body.speed_limit_kbps = limit;
  const username = el('dd-user').value.trim();
  if (username) body.auth = { username, password: el('dd-pass').value };
}

async function submit(start) {
  const session = ctx;
  if (!session || !session.mode) return;
  // Where to save comes first: nothing starts before the folder is known.
  if (!(await folder.ask())) return;
  if (ctx !== session) return;
  const mode = session.mode;
  const body = {
    url: session.url, page_url: '', filename: '', mode, headers: {}, connections: null,
    media: null, source: 'app', open_app: false, start, target_dir: folder.value(),
  };
  advancedFields(body);
  if (mode === 'file') {
    body.filename = el('dd-filename').value.trim().slice(0, 250);
  } else if (mode === 'media') {
    const kind = kindControl.value;
    body.filename = el('dd-media-name').value.trim().slice(0, 250);
    const format = el('dd-format').value || 'auto';
    const height = selectedQuality()?.height || 0;
    body.media = mediaChoice({
      kind, videoFormat: format, height, transcript: el('dd-subs').checked,
      alsoAudio: el('dd-also-audio').checked, whisper: el('dd-whisper').checked,
    });
    // Remember the last choices for next time (and for the extension).
    const remembered = { save_transcript: el('dd-subs').checked, whisper_fallback: el('dd-whisper').checked };
    if (kind === 'video') Object.assign(remembered, { media_kind: 'video', video_format: format, video_height: height,
      save_audio_too: el('dd-also-audio').checked });
    if (kind === 'audio') remembered.media_kind = 'audio';
    updateSettings({ download: remembered });
  }
  el('dd-submit').disabled = true;
  el('dd-queue').disabled = true;
  try {
    const response = await post('/api/downloads', body);
    const record = response?.record && typeof response.record === 'object' ? response.record : response;
    const duplicate = response?.duplicate === true || record?.duplicate === true;
    if (el('download-dialog').open) el('download-dialog').close();
    if (duplicate) {
      toast('Bu dosya zaten listede', { type: 'info' });
      handlers.onDuplicate(record);
      return;
    }
    toast(start ? 'İndirme başladı.' : 'Kuyruğa eklendi. “Kuyruğu başlat” ya da zamanlayıcı ile iner.', { type: 'success' });
    handlers.onCreated(record);
  } catch (error) {
    toastError(error);
  } finally {
    el('dd-submit').disabled = false;
    el('dd-queue').disabled = false;
  }
}
