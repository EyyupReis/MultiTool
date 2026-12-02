// Browser-extension setup shared by the Ayarlar card, the downloads banner and the sidebar:
// status loading, the one-click install flow (configure → optional restart → poll) and fallbacks.
// Every change is broadcast as emit('extension', ext); 'extension-fallback' asks the card to show manual steps.

import { get, post } from './api.js';
import { confirmDialog } from './components/dialogs.js';
import { toast } from './components/toast.js';
import {
  POLL_INTERVAL_MS, browserName, installedBrowsers, joinNames, pollVerdict, restartPrompt, subjectName, withSuffix,
} from './logic/extension.js';
import { emit } from './state.js';

export const ext = {
  status: null,        // GET /api/extension/status
  statusError: null,   // ApiError when the status endpoint failed
  info: null,          // GET /api/extension/info (version, folder, download_url)
  busy: '',            // '' | 'installing' | 'restarting'
  manualSteps: null,   // last manual_steps from POST /api/extension/install
  folder: '',          // last known extension folder
  restarted: new Set(),
  forceManual: false,  // auto install failed → keep the manual section open
};

const changed = () => emit('extension', ext);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const ids = value => (Array.isArray(value) ? value.filter(id => typeof id === 'string') : []);

function absorb(data) {
  if (typeof data?.folder === 'string' && data.folder) ext.folder = data.folder;
  if (Array.isArray(data?.manual_steps) && data.manual_steps.length) ext.manualSteps = data.manual_steps;
}

let lastRefresh = 0;
let inflight = null;
export function refreshExtensionStatus() {
  if (inflight) return inflight;
  lastRefresh = Date.now();
  inflight = get('/api/extension/status')
    .then(status => {
      ext.status = status;
      ext.statusError = null;
      absorb(status);
    })
    .catch(error => { ext.statusError = error; })
    .then(() => {
      inflight = null;
      changed();
      return ext.status;
    });
  return inflight;
}

export async function loadExtensionInfo() {
  try {
    ext.info = await get('/api/extension/info');
    absorb(ext.info);
  } catch {
    ext.info = null;
  }
  changed();
  return ext.info;
}

/** Quietly re-check when the user comes back to the window (they may have installed it by hand). */
export function watchExtensionOnFocus() {
  window.addEventListener('focus', () => {
    if (ext.busy || Date.now() - lastRefresh < 5000) return;
    if (ext.status && installedBrowsers(ext.status).every(b => b.loaded === true)) return;
    refreshExtensionStatus();
  });
}

function setBusy(value) {
  ext.busy = value;
  changed();
}

function fallback(message) {
  ext.forceManual = true;
  toast(`${message} Ayarlar’daki “Elle kur” bölümünde klasör ve adımlar hazır.`, { type: 'error', timeout: 10000 });
  emit('extension-fallback');
  return 'failed';
}

const nameList = list => joinNames(list.map(id => browserName(ext.status, id)));

async function pollAfterRestart(targets) {
  for (let attempt = 1; ; attempt += 1) {
    await sleep(POLL_INTERVAL_MS);
    try {
      ext.status = await get('/api/extension/status');
      ext.statusError = null;
    } catch (error) {
      ext.statusError = error;
    }
    changed();
    const verdict = pollVerdict(ext.status, targets, attempt);
    if (verdict !== 'wait') return verdict;
  }
}

async function flow() {
  setBusy('installing');
  let result;
  try {
    result = await post('/api/extension/install', { restart: false, browser: null });
  } catch (error) {
    return fallback(`Uzantı otomatik eklenemedi: ${error.message}`);
  }
  absorb(result);
  await refreshExtensionStatus();
  const configured = ids(result?.configured);
  const needsRestart = ids(result?.needs_restart);
  if (!configured.length && !needsRestart.length) {
    return fallback('Bu tarayıcı otomatik ayarlanamadı.');
  }

  if (!needsRestart.length) {
    const names = nameList(configured) || subjectName(ext.status) || 'Tarayıcı';
    const verdict = pollVerdict(ext.status, configured, 0, 0);
    if (verdict === 'loaded') {
      toast(`Uzantı ${withSuffix(names, 'dat')} eklendi ✓`, { type: 'success', timeout: 6000 });
      return 'loaded';
    }
    toast(`Hazır. ${names} bir sonraki açılışta uzantıyla birlikte açılacak — başka bir şey yapman gerekmiyor.`, { type: 'success', timeout: 8000 });
    return 'configured';
  }

  const waitingNames = nameList(needsRestart);
  const { ok } = await confirmDialog(restartPrompt(needsRestart.map(id => browserName(ext.status, id))));
  if (!ok) {
    toast(`Tamam. ${waitingNames} kapatılıp açıldığında uzantı kendiliğinden yüklenecek.`, { type: 'info', timeout: 8000 });
    return 'later';
  }

  setBusy('restarting');
  try {
    result = await post('/api/extension/install', { restart: true, browser: null });
  } catch (error) {
    return fallback(`${withSuffix(waitingNames, 'acc')} yeniden başlatamadım: ${error.message}`);
  }
  absorb(result);
  const restarted = ids(result?.restarted);
  if (!restarted.length) {
    toast(`${withSuffix(waitingNames, 'acc')} kendin kapatıp aç; uzantı açılışta kendiliğinden yüklenecek.`, { type: 'info', timeout: 9000 });
    await refreshExtensionStatus();
    return 'later';
  }
  for (const id of restarted) ext.restarted.add(id);
  const names = nameList(restarted);
  const verdict = await pollAfterRestart(restarted);
  if (verdict === 'loaded') {
    toast(`Uzantı ${withSuffix(names, 'dat')} eklendi ✓`, { type: 'success', timeout: 7000 });
  } else if (verdict === 'restarted') {
    toast(`${names} yeniden başlatıldı. Uzantı artık her açılışta yükleniyor; araç çubuğundaki yapboz simgesinden MultiTool’u sabitleyebilirsin.`, { type: 'success', timeout: 9000 });
  } else {
    return fallback(`${names} yeniden başlatıldı ama uzantı görünmüyor.`);
  }
  return verdict;
}

let running = null;
/** One-click install. Resolves to 'loaded' | 'restarted' | 'configured' | 'later' | 'failed'. */
export function runInstallFlow() {
  if (running) return running;
  running = flow()
    .catch(error => fallback(`Uzantı eklenemedi: ${error?.message || error}`))
    .finally(() => {
      running = null;
      setBusy('');
    });
  return running;
}
