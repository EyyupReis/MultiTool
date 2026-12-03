// Small DOM-side helpers shared by the mini window screens: screen switching, toast,
// theme sync, settings access and closing the window.

import { get, post, put } from '../api.js';
import { byId, setHidden } from '../dom.js';

const THEME_KEY = 'multitool-theme';
const META_COLORS = { dark: '#0c0e14', light: '#f4f5fb' };
const SCREENS = ['screen-loading', 'screen-message', 'screen-progress', 'screen-done', 'screen-add', 'screen-folder', 'screen-list', 'screen-group', 'screen-confirm'];

export function showScreen(id) {
  for (const screen of SCREENS) setHidden(byId(screen), screen !== id);
}

export function showMessage(title, text) {
  byId('message-title').textContent = title;
  byId('message-text').textContent = text || '';
  showScreen('screen-message');
}

let toastTimer = null;
export function toast(text, ms = 2600) {
  const node = byId('toast');
  node.textContent = text;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, ms);
}

export function setOffline(offline) {
  setHidden(byId('offline'), !offline);
  byId('app').classList.toggle('is-offline', Boolean(offline));
}

/** Close the app window. Chromium allows it for --app windows (single history entry). */
export function closeWindow() {
  window.close();
  setTimeout(() => toast('Pencere kapatılamadı — Alt+F4 ile kapatabilirsin.'), 400);
}

/* ───────────── theme ───────────── */

export function applyTheme(theme) {
  const value = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = value;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = META_COLORS[value];
  window.dispatchEvent(new CustomEvent('mini-theme', { detail: value }));
}

/** Follow theme changes made in the main window (same origin → storage event). */
export function watchTheme() {
  window.addEventListener('storage', event => {
    if (event.key === THEME_KEY && event.newValue) applyTheme(event.newValue);
  });
}

/* ───────────── settings ───────────── */

let settingsCache = null;

export async function loadSettings() {
  try {
    settingsCache = await get('/api/settings');
    const theme = settingsCache?.ui?.theme;
    if (theme === 'light' || theme === 'dark') {
      applyTheme(theme);
      try { localStorage.setItem(THEME_KEY, theme); } catch { /* storage unavailable */ }
    }
  } catch {
    settingsCache = settingsCache || null;
  }
  return settingsCache;
}

export const settings = () => settingsCache;

export async function updateSettings(patch) {
  settingsCache = await put('/api/settings', patch);
  return settingsCache;
}

/** Button feedback: briefly swap to a "copied" state. */
export function flashCopied(button) {
  button.classList.add('copied');
  setTimeout(() => button.classList.remove('copied'), 1200);
}

/* ───────────── folder chooser ───────────── */

/** Native folder dialog via the server: path | null (cancelled) | undefined (none on this system). */
export async function pickFolder(initial = '', title = 'Nereye kaydedilsin?') {
  const result = await post('/api/system/pick-folder', { initial, title });
  if (result?.busy) return null;
  if (!result?.available) return undefined;
  return result.path || null;
}

/** "/home/u/İndirilenler/x" → "~/İndirilenler/x" */
export function shortFolder(path) {
  return String(path || '').replace(/^\/home\/[^/]+(?=\/|$)/, '~').replace(/^[A-Za-z]:\\Users\\[^\\]+/, '~');
}
