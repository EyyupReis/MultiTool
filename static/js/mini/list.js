// Playlist / channel in the mini window: every video with the chosen outputs and quality.
// (Picking single videos is the main window's list dialog.) Nothing is queued before the
// whole list and the folder are known.

import { post } from '../api.js';
import { submitCollections } from '../collections.js';
import { byId, h, setHidden, setText } from '../dom.js';
import { CHANNEL_TABS, LIST_KIND_LABELS, channelTab, listKind, outputsSummary, waitingText } from '../logic/media.js';
import { diskState, estimateSize, sizeSummary, takesSeconds } from '../logic/group.js';
import { VIDEO_FORMATS, VIDEO_HEIGHTS } from '../logic/settings.js';
import { startGroup } from './group.js';
import { closeWindow, pickFolder, settings, shortFolder, showMessage, showScreen } from './shared.js';

const MAX_ENTRIES = 10000;

export function startList(url) {
  const el = {};
  for (const id of ['title', 'sub', 'tab-row', 'tab', 'video', 'audio', 'transcript', 'quality-row', 'quality', 'folder',
    'folder-change', 'summary', 'error', 'cancel', 'queue', 'start']) el[id] = byId(`l-${id}`);
  const prefs = settings()?.download || {};
  const kind = listKind(url) || 'playlist';
  let data = null;
  let folder = prefs.last_folder || prefs.folder || '';
  let chosen = false;
  let busy = false;
  let controller = null;

  el.tab.replaceChildren(...CHANNEL_TABS.map(tab => h('option', { value: tab.id, text: tab.label })));
  el.tab.value = channelTab(url);
  setHidden(el['tab-row'], kind !== 'channel');
  el.quality.replaceChildren(...VIDEO_HEIGHTS.map(o => h('option', { value: String(o.id), text: o.label })));
  el.quality.value = String(prefs.video_height || 0);
  if (!el.quality.value) el.quality.value = '0';
  el.video.checked = prefs.media_kind !== 'audio';
  el.audio.checked = prefs.media_kind === 'audio' || Boolean(prefs.save_audio_too);
  el.transcript.checked = Boolean(prefs.save_transcript);

  function render() {
    const outputs = { video: el.video.checked, audio: el.audio.checked, transcript: el.transcript.checked,
      height: Number(el.quality.value) || 0 };
    setHidden(el['quality-row'], !outputs.video);
    const size = data ? estimateSize(data.entries, new Set(data.entries.map(entry => entry.url)), data.rates, outputs) : null;
    const sizeText = size && data.kind !== 'playlists'
      ? sizeSummary(size, data.free_bytes, takesSeconds(size, data.speed_bps, data.pace_seconds)) : '';
    setText(el.summary, [outputsSummary(outputs) || 'En az birini seç: video, ses ya da transkript.', sizeText].filter(Boolean).join(' '));
    el.summary.dataset.disk = sizeText ? diskState(size, data.free_bytes) : '';
    setText(el.folder, shortFolder(folder) || 'İndirilenler');
    el.folder.title = folder;
    const ready = !busy && Boolean(data?.entries.length) && (outputs.video || outputs.audio || outputs.transcript);
    el.start.disabled = !ready;
    el.queue.disabled = !ready;
    setText(el.start.querySelector('span'), data ? `Tümünü indir (${data.count})` : 'Tümünü indir');
  }

  async function load() {
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    data = null;
    render();
    setText(el.error, '');
    setText(el.title, 'Liste okunuyor…');
    const started = Date.now();
    const tick = setInterval(() => setText(el.sub, waitingText('Uzun kanallarda bir dakika sürebilir.', started)), 500);
    try {
      const result = await post('/api/media/list', { url, tab: el.tab.value, limit: MAX_ENTRIES }, { signal });
      if (signal.aborted) return;
      data = result;
      const noun = data.kind === 'playlists' ? 'oynatma listesi' : 'video';
      setText(el.title, data.title || LIST_KIND_LABELS[kind]);
      el.title.title = data.title || '';
      document.title = `${data.title || 'Liste'} · MultiTool`;
      clearInterval(tick);
      setText(el.sub, `${LIST_KIND_LABELS[data.kind] || 'Liste'} · ${data.count} ${noun}`);
    } catch (error) {
      if (signal.aborted) return;
      setText(el.title, 'Liste okunamadı');
      setText(el.error, error.message || 'Liste okunamadı.');
    } finally {
      clearInterval(tick);
      if (!signal.aborted) render();
    }
  }

  async function chooseFolder() {
    const picked = await pickFolder(folder, 'Liste nereye kaydedilsin?').catch(() => null);
    if (picked) {
      folder = picked;
      chosen = true;
      render();
    }
    return picked;
  }

  async function submit(start) {
    if (busy || !data) return;
    setText(el.error, '');
    if (!chosen && prefs.ask_folder !== false) {
      const picked = await chooseFolder();
      if (picked === null) return;
      if (picked === undefined) {
        chosen = true;
        setText(el.error, 'Klasör penceresi yok; gösterilen klasöre kaydedilecek. Onaylamak için yeniden bas.');
        return;
      }
    }
    if (busy || !data) return;
    busy = true;
    render();
    el.tab.disabled = true;
    try {
      const result = await submitCollections(post, data, new Set(data.entries.map(entry => entry.url)), {
        targetDir: folder, video: el.video.checked, audio: el.audio.checked, transcript: el.transcript.checked,
        height: Number(el.quality.value) || 0, start,
        videoFormat: VIDEO_FORMATS.some(f => f.id === prefs.video_format) ? prefs.video_format : 'mp4',
      }, (step, all) => setText(el.sub, `Liste ${step}/${all} okunuyor…`));
      const failed = result.failed.length ? ` Okunamayan: ${result.failed.join(', ')}.` : '';
      const skipped = result.skipped ? ` ${result.skipped} tanesi daha önce indirilmiş, atlandı.` : '';
      const twice = result.duplicates ? ` ${result.duplicates} tanesi zaten listedeydi.` : '';
      if (start && result.group_id && data.kind !== 'playlists') {
        history.replaceState(null, '', `/mini?group=${encodeURIComponent(result.group_id)}`);
        startGroup({ group: result.group_id });
        return;
      }
      showMessage(start ? 'İndirme başladı' : 'Kuyruğa eklendi',
        `${result.created} video · ${shortFolder(result.folder)}.${twice}${skipped}${failed} İlerleme ana penceredeki İndirmeler bölümünde.`);
      post('/api/app/open', { view: 'downloads' }).catch(() => {});
    } catch (error) {
      setText(el.error, error.message || 'Liste eklenemedi.');
    } finally {
      busy = false;
      el.tab.disabled = false;
      render();
    }
  }

  for (const id of ['video', 'audio', 'transcript', 'quality']) el[id].addEventListener('change', render);
  el.tab.addEventListener('change', load);
  el['folder-change'].addEventListener('click', chooseFolder);
  el.cancel.addEventListener('click', closeWindow);
  el.queue.addEventListener('click', () => submit(false));
  el.start.addEventListener('click', () => submit(true));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !byId('screen-list').hidden) closeWindow();
  });
  showScreen('screen-list');
  load();
}
