// Entry point: boots theme, settings, sidebar, views and the query-string router.

import { $$, byId } from './dom.js';
import { initExtensionBanner } from './components/extension-banner.js';
import { closeMenu } from './components/menu.js';
import { refreshExtensionStatus, watchExtensionOnFocus } from './extension.js';
import { toast, toastError } from './components/toast.js';
import { VIEWS, buildSearch, navigate, onRoute, parseRoute, startRouter } from './router.js';
import { initSidebar, setActiveNav } from './sidebar.js';
import { flushSettings, loadSettings, onSettingsSaveError, state, updateSettings } from './state.js';
import { initTheme, syncThemeFromSettings } from './theme.js';
import { focusAddBar, initDownloadsView, showDownloadsView, startDownloadsPolling } from './views/downloads.js';
import { initNewView, showNewView } from './views/new.js';
import { initSettingsView, showSettingsView } from './views/settings.js';
import {
  confirmLeave, hideTranscriptsView, initTranscriptsView, showTranscriptsView,
} from './views/transcripts.js';

const TITLES = { downloads: 'İndirmeler', transcripts: 'Transkriptler', new: 'Yeni transkript', settings: 'Ayarlar' };
let shownSearch = '';
let currentJobShown = null;

function go(route, options) {
  navigate(route, options);
}

async function show(route, origin) {
  closeMenu(false);
  const leavingDetail = state.view === 'transcripts';
  const sameDetail = route.view === 'transcripts';
  if (leavingDetail && (!sameDetail || route.job !== currentJobShown)) {
    if (!(await confirmLeave())) {
      // Stay: restore the URL we were showing.
      window.history.replaceState({}, '', `${window.location.pathname}${shownSearch}`);
      return;
    }
  }
  if (state.view === 'transcripts' && route.view !== 'transcripts') hideTranscriptsView();
  const changed = state.view !== route.view;
  state.view = route.view;
  shownSearch = buildSearch(route);
  for (const section of $$('.view')) section.hidden = section.dataset.view !== route.view;
  setActiveNav(route.view);
  document.title = `${TITLES[route.view]} · MultiTool`;
  if (route.view === 'downloads') showDownloadsView();
  if (route.view === 'transcripts') { currentJobShown = route.job; await showTranscriptsView(route); }
  if (route.view === 'new') showNewView();
  if (route.view === 'settings') showSettingsView();
  if (changed) {
    byId('main').scrollTop = 0;
    if (origin !== 'boot') updateSettings({ ui: { last_view: route.view } }, { silent: true });
  }
}

function wireNavigation() {
  document.addEventListener('click', event => {
    const link = event.target.closest('a[data-nav]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    go({ view: link.dataset.nav });
    if (link.dataset.nav === 'new') byId('main').focus({ preventScroll: true });
  });

  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable;
    if (typing || document.querySelector('dialog[open]')) return;
    if (event.key.toLowerCase() === 'n') {
      event.preventDefault();
      go({ view: 'new' });
    } else if (event.key === '/' && state.view === 'downloads') {
      event.preventDefault();
      focusAddBar();
    }
  });

  window.addEventListener('pagehide', () => { flushSettings(); });
}

async function boot() {
  initTheme();
  initSidebar();
  onSettingsSaveError(error => toast(`Ayarlar kaydedilemedi: ${error.message}`, { type: 'error' }));

  try {
    await loadSettings();
    syncThemeFromSettings();
  } catch (error) {
    toastError(error);
  }

  initDownloadsView();
  initTranscriptsView({ navigate: go });
  initNewView({ navigate: go });
  initSettingsView();
  initExtensionBanner({ navigate: go });
  wireNavigation();
  startRouter();
  onRoute((route, origin) => show(route, origin));

  const lastView = VIEWS.includes(state.settings.ui?.last_view) ? state.settings.ui.last_view : 'downloads';
  const route = parseRoute(window.location.search, lastView);
  window.history.replaceState({}, '', `${window.location.pathname}${buildSearch(route)}`);
  await show(route, 'boot');
  startDownloadsPolling();
  // First-run nudge + sidebar dot: one status check at start, then again whenever the window regains focus.
  refreshExtensionStatus();
  watchExtensionOnFocus();
  document.documentElement.classList.add('ready');
}

boot().catch(error => {
  console.error(error);
  toastError(error);
});
