// Theme switching: data-theme on <html>, localStorage for flash-free boot,
// settings.ui.theme on the server as the source of truth.

import { byId, setIcon } from './dom.js';
import { emit, state, updateSettings } from './state.js';

const STORAGE_KEY = 'multitool-theme';
const META_COLORS = { dark: '#0f1115', light: '#f5f6fa' };

export function currentTheme() {
  return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
}

export function applyTheme(theme) {
  const value = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = value;
  try { localStorage.setItem(STORAGE_KEY, value); } catch { /* ignore */ }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = META_COLORS[value];
  const toggle = byId('theme-toggle');
  if (toggle) {
    const dark = value === 'dark';
    toggle.setAttribute('aria-label', dark ? 'Açık temaya geç' : 'Koyu temaya geç');
    setIcon(toggle.querySelector('svg'), dark ? 'sun' : 'moon');
  }
  emit('theme', value);
}

export function setTheme(theme) {
  applyTheme(theme);
  updateSettings({ ui: { theme: currentTheme() } });
}

export function initTheme() {
  applyTheme(currentTheme());
  byId('theme-toggle').addEventListener('click', () => setTheme(currentTheme() === 'dark' ? 'light' : 'dark'));
}

/** After settings load: the server's theme wins (it may have been changed elsewhere). */
export function syncThemeFromSettings() {
  const theme = state.settings?.ui?.theme;
  if ((theme === 'light' || theme === 'dark') && theme !== currentTheme()) applyTheme(theme);
}
