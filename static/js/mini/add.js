// Add mode (/mini?add=<url>): IDM's "download file info" dialog, opened by the server's
// clipboard monitor. Probes the link, offers name/quality/connections, then either starts
// the download (and turns this window into its progress view) or queues it and closes.

import { post } from '../api.js';
import { byId, copyText, h, setHidden, setIcon, setText } from '../dom.js';
import { formatBytes } from '../format.js';
import { categoryFromName, normalizeUrl } from '../logic/downloads.js';
import {
  buildAddRequest, categoryLabel, clampInt, CONTAINERS, filenameFromUrl, formatDurationClock,
  hostOf, pickQuality, videoQualityOptions,
} from './logic.js';
import {
  closeWindow, flashCopied, pickFolder, settings, shortFolder, showMessage, showScreen, toast,
} from './shared.js';

const PROBE_TIMEOUT_MS = 50_000;

/** Click + arrow-key behaviour for a role=radiogroup of buttons with data-value. */
function radioGroup(container, onChange) {
  const items = () => [...container.querySelectorAll('[role="radio"]')];
  const select = (button, focus = false) => {
    for (const item of items()) {
      const on = item === button;
      item.setAttribute('aria-checked', String(on));
      item.tabIndex = on ? 0 : -1;
    }
    if (focus) button.focus();
    onChange(button.dataset.value);
  };
  container.addEventListener('click', event => {
    const button = event.target.closest('[role="radio"]');
    if (button && container.contains(button)) select(button);
  });
  container.addEventListener('keydown', event => {
    const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
    if (!(event.key in keys)) return;
    event.preventDefault();
    const list = items();
    const i = list.findIndex(item => item.getAttribute('aria-checked') === 'true');
    select(list[(i + keys[event.key] + list.length) % list.length], true);
  });
  return {
    set(value) {
      const button = items().find(item => item.dataset.value === String(value)) || items()[0];
      if (button) select(button);
    },
  };
}

export function startAdd(rawUrl, { onStarted }) {
  const url = normalizeUrl(rawUrl);
  if (!url) {
    document.title = 'Geçersiz bağlantı';
    showMessage('Geçersiz bağlantı', 'Yalnızca http(s) adresleri indirilebilir.');
    return;
  }

  const el = {
    icon: byId('a-icon'), host: byId('a-host'), pill: byId('a-pill'), url: byId('a-url'),
    probing: byId('a-probing'), probingText: byId('a-probing-text'), failed: byId('a-failed'), failedText: byId('a-failed-text'),
    file: byId('a-file'), filename: byId('a-filename'), size: byId('a-size'), cat: byId('a-cat'),
    media: byId('a-media'), title: byId('a-title'), duration: byId('a-duration'),
    kind: byId('a-kind'), videoOpts: byId('a-video-opts'), audioOpts: byId('a-audio-opts'),
    quality: byId('a-quality'), container: byId('a-container'),
    folder: byId('a-folder'), conns: byId('a-conns'), connsOut: byId('a-conns-out'),
    error: byId('a-error'), cancel: byId('a-cancel'), queue: byId('a-queue'), start: byId('a-start'),
  };
  const host = hostOf(url);
  const prefs = settings()?.download || {};

  const state = {
    probe: null,
    failed: false,
    kind: prefs.media_kind === 'audio' ? 'audio' : 'video',
    height: 0,
    container: CONTAINERS.some(c => c.id === prefs.video_format) ? prefs.video_format : 'mp4',
    submitting: false,
  };

  document.title = `Yeni indirme · ${host || 'bağlantı'}`;
  showScreen('screen-add');
  setText(el.host, host);
  setText(el.url, url);
  el.url.title = url;
  let folder = prefs.last_folder || prefs.folder || '';
  let folderChosen = false;
  const renderFolder = () => {
    setText(el.folder, shortFolder(folder) || 'İndirilenler');
    el.folder.title = folder;
  };
  renderFolder();
  const chooseFolder = async () => {
    const picked = await pickFolder(folder, 'Nereye kaydedilsin?').catch(() => null);
    if (picked) {
      folder = picked;
      folderChosen = true;
      renderFolder();
    }
    return picked;
  };
  byId('a-folder-change').addEventListener('click', () => chooseFolder());
  el.conns.value = String(clampInt(prefs.connections, 1, 16, 8));
  setText(el.connsOut, el.conns.value);

  /* ───────────── controls ───────────── */

  const kindGroup = radioGroup(el.kind, value => {
    state.kind = value;
    setHidden(el.videoOpts, value !== 'video');
    setHidden(el.audioOpts, value !== 'audio');
    el.icon.dataset.cat = value;
    setIcon(el.icon.querySelector('svg'), value);
  });

  el.container.replaceChildren(...CONTAINERS.map(c =>
    h('button', { type: 'button', role: 'radio', 'aria-checked': 'false', dataset: { value: c.id }, text: c.label })));
  const containerGroup = radioGroup(el.container, value => { state.container = value; });
  const qualityGroup = radioGroup(el.quality, value => { state.height = Number(value) || 0; });

  el.conns.addEventListener('input', () => setText(el.connsOut, el.conns.value));
  el.cancel.addEventListener('click', closeWindow);
  el.start.addEventListener('click', () => submit(true));
  el.queue.addEventListener('click', () => submit(false));
  byId('a-url-copy').addEventListener('click', async event => {
    if (await copyText(url)) flashCopied(event.currentTarget);
  });
  document.addEventListener('keydown', onKey);

  function onKey(event) {
    if (byId('screen-add').hidden) return;
    if (event.key === 'Escape') { event.preventDefault(); closeWindow(); }
    if (event.key === 'Enter' && !(event.target instanceof HTMLButtonElement)) {
      event.preventDefault();
      submit(true);
    }
  }

  /* ───────────── probe ───────────── */

  function setPill(text, tone) {
    setText(el.pill, text);
    el.pill.dataset.tone = tone;
  }

  function showDirect(probe) {
    const name = probe.filename || filenameFromUrl(url);
    el.filename.value = name;
    const category = categoryFromName(name);
    setText(el.size, probe.filesize ? formatBytes(probe.filesize) : 'Bilinmiyor');
    setText(el.cat, categoryLabel(category));
    el.icon.dataset.cat = category;
    setIcon(el.icon.querySelector('svg'), category);
    setPill(categoryLabel(category), 'success');
    setHidden(el.file, false);
  }

  function showMedia(probe) {
    setText(el.title, probe.title || filenameFromUrl(url) || host);
    el.title.title = probe.title || '';
    setText(el.duration, formatDurationClock(probe.duration));
    const options = videoQualityOptions(probe);
    el.quality.replaceChildren(...options.map(option => h('button', {
      type: 'button', role: 'radio', class: 'q-opt', 'aria-checked': 'false', dataset: { value: String(option.height) },
      title: option.label,
    }, h('span', { class: 'q-label', text: option.label }), h('span', { class: 'q-size', text: option.sizeText || (option.height ? 'Boyut bilinmiyor' : 'Önerilen') }))));
    qualityGroup.set(pickQuality(options, prefs.video_height));
    const hasVideo = (probe.video || []).length > 0;
    kindGroup.set(hasVideo ? state.kind : 'audio');
    el.kind.querySelector('[data-value="video"]').disabled = !hasVideo;
    containerGroup.set(state.container);
    setPill(hasVideo ? 'Video' : 'Ses', 'success');
    setHidden(el.media, false);
  }

  function showFailure(message) {
    state.failed = true;
    setText(el.failedText, `${message || 'Bağlantı incelenemedi.'} Yine de indirmeyi deneyebilirsin; tür otomatik belirlenir.`);
    setHidden(el.failed, false);
    setPill('İncelenemedi', 'warning');
    setText(el.start.querySelector('span'), 'Yine de indir');
    el.icon.dataset.cat = 'other';
  }

  async function probe() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
    const slow = setTimeout(() => setText(el.probingText, 'Biraz uzun sürüyor… Beklemeden "Şimdi indir" diyebilirsin.'), 8000);
    try {
      const result = await post('/api/media/probe', { url, page_url: '', headers: {} }, { signal: controller.signal });
      state.probe = result;
      if (result?.is_list) {
        // Playlists / channels have their own dialog (all videos, audio, transcripts) in the app.
        await post('/api/app/open', { view: 'downloads' }).catch(() => {});
        showMessage('Oynatma listesi / kanal', 'Listenin tamamı için ana penceredeki “Ekle” alanına bu bağlantıyı yapıştır: tüm videoları, sesleri ve transkriptleri tek seferde indirebilirsin.');
        return;
      }
      if (result?.direct) showDirect(result);
      else if ((result?.video || []).length || (result?.audio || []).length) showMedia(result);
      else showFailure('Bu bağlantıda indirilebilir içerik bulunamadı.');
    } catch (error) {
      showFailure(error?.name === 'AbortError' ? 'İnceleme zaman aşımına uğradı.' : error?.message);
    } finally {
      clearTimeout(timeout);
      clearTimeout(slow);
      setHidden(el.probing, true);
    }
  }

  /* ───────────── submit ───────────── */

  async function submit(start) {
    if (state.submitting) return;
    if (state.probe?.direct && !el.filename.value.trim()) {
      el.filename.classList.add('invalid');
      el.filename.focus();
      return;
    }
    el.filename.classList.remove('invalid');
    if (!folderChosen && prefs.ask_folder !== false) {
      // Nothing starts (or joins the queue) before the folder is known.
      const picked = await chooseFolder();
      if (picked === null) return;
      if (picked === undefined) {
        folderChosen = true;
        setText(el.error, 'Klasör seçme penceresi yok; gösterilen klasöre kaydedilecek. Onaylamak için yeniden bas.');
        return;
      }
    }
    state.submitting = true;
    for (const b of [el.start, el.queue]) b.disabled = true;
    setText(el.error, '');
    const body = buildAddRequest({
      url,
      probe: state.probe,
      failed: state.failed,
      filename: el.filename.value,
      kind: state.kind,
      height: state.height,
      container: state.container,
      connections: el.conns.value,
      start,
    });
    body.target_dir = folder;
    try {
      const record = await post('/api/downloads', body);
      if (!record?.id) throw new Error('Sunucu geçersiz yanıt döndürdü.');
      document.removeEventListener('keydown', onKey);
      if (record.duplicate) {
        onStarted(record.id, 'Bu dosya zaten listede');
      } else if (start) {
        onStarted(record.id);
      } else {
        toast('Kuyruğa eklendi');
        setTimeout(closeWindow, 700);
      }
    } catch (error) {
      state.submitting = false;
      for (const b of [el.start, el.queue]) b.disabled = false;
      setText(el.error, error.message || 'İndirme eklenemedi.');
      el.error.title = error.message || '';
    }
  }

  probe();
  el.start.focus();
}
