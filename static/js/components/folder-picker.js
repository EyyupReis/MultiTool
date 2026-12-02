// "Kaydedilecek yer" row shared by the download and playlist dialogs.
// "Değiştir…" opens the native folder chooser through the server (kdialog / zenity /
// Windows / macOS). Without a native chooser the row turns into a path text field.
// ask(): used when settings.download.ask_folder is on — the chooser opens before a download
// starts and nothing starts when it is cancelled.

import { post } from '../api.js';
import { setHidden, setText } from '../dom.js';
import { folderLabel, homeOf, initialFolder } from '../logic/media.js';
import { state } from '../state.js';
import { promptDialog } from './dialogs.js';
import { toast, toastError } from './toast.js';

/** Native chooser: path | null (cancelled) | undefined (no chooser on this system). */
export async function pickFolder(initial = '', title = 'İndirilecek klasörü seç') {
  const result = await post('/api/system/pick-folder', { initial, title });
  if (result?.busy) {
    toast('Klasör seçme penceresi zaten açık.', { type: 'info' });
    return null;
  }
  if (!result?.available) return undefined;
  return result.path || null;
}

/**
 * One folder for a batch without a folder row (toplu ekle, içe aktar).
 * Path, '' when the setting says not to ask (default folder), null when cancelled.
 */
export async function askFolder(title = 'Nereye kaydedilsin?') {
  if (state.settings?.download?.ask_folder === false) return '';
  const initial = initialFolder(state.settings, state.health);
  const picked = await pickFolder(initial, title);
  if (picked !== undefined) return picked;
  return (await promptDialog({ title, label: 'Klasör yolu', value: initial, confirmLabel: 'Kaydet' })) || null;
}

/**
 * Wire a folder row. ids: {row, path, input, change}.
 * Returns {reset(), value(), ask(), chosen()}.
 */
export function folderRow({ path, input, change, row }) {
  let value = '';
  let explicit = false;     // the user picked a folder in this dialog session
  let manual = false;       // no native chooser: typing mode

  const home = () => homeOf(state.health?.download_folder || '');

  function render() {
    const shown = value || state.health?.download_folder || '';
    setText(path, folderLabel(shown, home()));
    path.title = shown;
    setHidden(path, manual);
    setHidden(input, !manual);
    if (manual && document.activeElement !== input) input.value = value;
  }

  async function choose(title) {
    change.disabled = true;
    try {
      const picked = await pickFolder(value || state.health?.download_folder || '', title);
      if (picked === undefined) {
        manual = true;
        render();
        input.focus();
        toast('Bu sistemde klasör seçme penceresi yok; yolu elle yazabilirsin.', { type: 'info' });
        return undefined;
      }
      if (picked) {
        value = picked;
        explicit = true;
        row.classList.remove('attention');
        render();
      }
      return picked;
    } catch (error) {
      toastError(error);
      return null;
    } finally {
      change.disabled = false;
    }
  }

  change.addEventListener('click', () => choose());
  input.addEventListener('input', () => {
    value = input.value.trim();
    explicit = Boolean(value);
  });

  return {
    reset() {
      value = initialFolder(state.settings, state.health);
      explicit = false;
      manual = false;
      row.classList.remove('attention');
      render();
    },
    value: () => value,
    chosen: () => explicit,
    /**
     * Ask where to save when the setting says so and nothing was chosen yet.
     * Resolves true to continue (folder known), false when the user cancelled.
     */
    async ask(title = 'Nereye kaydedilsin?') {
      if (explicit || manual || state.settings?.download?.ask_folder === false) return true;
      row.classList.add('attention');
      const picked = await choose(title);
      if (picked === undefined) return false;    // no chooser: the path is now a field; press again to confirm
      return Boolean(picked);
    },
  };
}
