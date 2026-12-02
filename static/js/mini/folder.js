// "Nereye kaydedilsin?" screen of the mini window for downloads handed over by the browser
// (awaiting_folder). The native folder chooser opens right away, like a browser's
// "Save as" — but unlike the browser nothing is transferred before a folder is chosen.
// Choosing a folder starts the download at once (POST /api/downloads/{id}/folder);
// "Vazgeç" removes it.

import { del, enc, post } from '../api.js';
import { byId, setHidden, setText } from '../dom.js';
import { closeWindow, pickFolder, settings, shortFolder, showScreen, updateSettings } from './shared.js';

export function createFolderView(id) {
  const el = {
    name: byId('f-name'), host: byId('f-host'), folder: byId('f-folder'), input: byId('f-folder-input'),
    change: byId('f-change'), start: byId('f-start'), cancel: byId('f-cancel'), error: byId('f-error'),
    dontAsk: byId('f-dont-ask'),
  };
  let target = '';
  let manual = false;
  let asked = false;
  let busy = false;
  let record = null;
  let described = false;

  /** Page videos: show the real title and thumbnail (the page was already read in the background). */
  async function describe(next) {
    if (described || next.kind !== 'media') return;
    described = true;
    try {
      const probe = await post('/api/media/probe', { url: next.url, page_url: next.page_url || '', headers: {} });
      if (!probe || probe.direct || probe.is_list) return;
      setText(byId('f-title'), probe.title || '');
      const minutes = !probe.duration ? '' : probe.duration < 60 ? `${Math.round(probe.duration)} sn` : `${Math.round(probe.duration / 60)} dk`;
      setText(byId('f-meta'), [probe.uploader, minutes].filter(Boolean).join(' · '));
      if (probe.thumbnail) byId('f-thumb').src = probe.thumbnail;
      setHidden(byId('f-thumb'), !probe.thumbnail);
      setHidden(byId('f-media'), false);
      setText(el.name, 'Nereye kaydedilsin?');
      document.title = `Nereye kaydedilsin? · ${probe.title || ''}`;
    } catch { /* the name from the record stays */ }
  }

  function renderFolder() {
    const shown = target || record?.target_dir || '';
    setText(el.folder, shortFolder(shown) || 'Varsayılan indirme klasörü');
    el.folder.title = shown;
    setHidden(el.folder, manual);
    setHidden(el.input, !manual);
  }

  async function choose(autoStart) {
    if (busy) return;
    el.change.disabled = true;
    try {
      const picked = await pickFolder(target || record?.target_dir || '', 'Nereye kaydedilsin?');
      if (picked === undefined) {
        manual = true;
        el.input.value = target || record?.target_dir || '';
        renderFolder();
        el.input.focus();
        return;
      }
      if (picked) {
        target = picked;
        renderFolder();
        if (autoStart) await start();
      }
    } catch (error) {
      setText(el.error, error.message || 'Klasör seçilemedi.');
    } finally {
      el.change.disabled = false;
    }
  }

  async function start() {
    if (busy) return;
    busy = true;
    el.start.disabled = true;
    setText(el.error, '');
    if (manual) target = el.input.value.trim();
    try {
      await post(`/api/downloads/${enc(id)}/folder`, { target_dir: target, start: true });
      if (el.dontAsk.checked) await updateSettings({ download: { ask_folder: false } }).catch(() => {});
      // The progress poll picks the started download up from here.
    } catch (error) {
      setText(el.error, error.message || 'İndirme başlatılamadı.');
    } finally {
      busy = false;
      el.start.disabled = false;
    }
  }

  el.change.addEventListener('click', () => choose(false));
  el.start.addEventListener('click', start);
  el.cancel.addEventListener('click', async () => {
    try { await del(`/api/downloads/${enc(id)}`); } catch { /* already gone */ }
    closeWindow();
  });
  el.input.addEventListener('keydown', event => { if (event.key === 'Enter') start(); });

  return {
    render(next) {
      record = next;
      if (byId('screen-folder').hidden) showScreen('screen-folder');
      if (!described || next.kind !== 'media') {
        document.title = `Nereye kaydedilsin? · ${next.filename || ''}`;
        setText(el.name, next.kind === 'media' ? 'Nereye kaydedilsin?' : (next.filename || 'Nereye kaydedilsin?'));
        el.name.title = next.filename || '';
      }
      let host = '';
      try { host = new URL(next.url).hostname; } catch { /* keep empty */ }
      setText(el.host, host);
      if (!target) target = settings()?.download?.last_folder || '';
      renderFolder();
      describe(next);
      if (!asked) {
        asked = true;
        el.start.focus();
        choose(true);   // like "Save as": the chooser opens at once; choosing starts the download
      }
    },
  };
}
