// Downloads view tools: command bar (toplu ekle, kuyruk, zamanlayıcı, dışa/içe aktar),
// footer stats + schedule line, drag & drop of links, Ctrl+V paste and the Delete key.

import { get, post } from '../api.js';
import { byId, h, setHidden, setIcon, setText } from '../dom.js';
import { openBatchDialog } from '../components/batch-dialog.js';
import { confirmDialog } from '../components/dialogs.js';
import { askFolder } from '../components/folder-picker.js';
import { openSchedulerDialog } from '../components/scheduler-dialog.js';
import { toast, toastError } from '../components/toast.js';
import { bulkResultText, exportFileName, importItems } from '../logic/batch.js';
import { UNFINISHED_STATUSES, isActive, statsText, statsTitle, urlsFromText } from '../logic/downloads.js';
import { nextRunText, schedulerSummary } from '../logic/scheduler.js';
import { sched, setQueueRunning } from '../scheduler.js';
import { on, state } from '../state.js';

const el = id => byId(id);
let tools = { addFlow: () => {}, refreshSoon: () => {}, removeSelected: () => {} };

// ───────────── kuyruk ─────────────

function queuedRecords() {
  return state.downloads.filter(record => record.in_queue === true && UNFINISHED_STATUSES.has(record.status));
}

function queueRunning() {
  if (typeof sched.status?.queue_running === 'boolean') return sched.status.queue_running;
  return queuedRecords().some(isActive);
}

function renderQueueButton() {
  const button = el('dl-queue');
  const running = queueRunning();
  const waiting = queuedRecords().filter(record => !isActive(record)).length;
  button.dataset.running = String(running);
  setIcon(button.querySelector('.i'), running ? 'stop' : 'play');
  setText(el('dl-queue-label'), running ? 'Kuyruğu durdur' : 'Kuyruğu başlat');
  setText(el('dl-queue-count'), String(waiting));
  setHidden(el('dl-queue-count'), running || waiting === 0);
  button.title = running
    ? 'Kuyruktaki indirmeler çalışıyor; durdurmak için tıkla'
    : waiting ? `${waiting} indirme kuyrukta bekliyor` : 'Kuyrukta bekleyen indirme yok. “Kuyruğa ekle” ile ekleyebilirsin.';
  button.disabled = !running && waiting === 0;
}

async function toggleQueue() {
  const running = queueRunning();
  const button = el('dl-queue');
  button.disabled = true;
  try {
    await setQueueRunning(!running);
    toast(running ? 'Kuyruk durduruldu.' : 'Kuyruk başlatıldı.', { type: 'success' });
  } catch (error) {
    toastError(error);
  } finally {
    tools.refreshSoon();
    renderQueueButton();
  }
}

// ───────────── zamanlayıcı ─────────────

function renderSchedule() {
  const scheduler = state.settings.scheduler || {};
  const enabled = Boolean(scheduler.enabled);
  setHidden(el('dl-sched-dot'), !enabled);
  setText(el('dl-sched-state'), `Zamanlayıcı: ${schedulerSummary(scheduler)}`);
  el('dl-scheduler').title = `Zamanlayıcı: ${schedulerSummary(scheduler)}`;
  const status = sched.status;
  let text = '';
  if (enabled && status) {
    const start = nextRunText(status.next_start);
    const stop = nextRunText(status.next_stop);
    if (status.queue_running && stop) text = `Kuyruk duracak: ${stop}`;
    else if (start) text = `Kuyruk başlayacak: ${start}`;
  }
  setText(el('dl-sched-text'), text);
  setHidden(el('dl-sched-info'), !text);
}

// ───────────── istatistik ─────────────

let statsAvailable = true;
let lastCompleted = -1;
let statsTimer = null;

async function refreshStats() {
  if (!statsAvailable) return;
  try {
    const stats = await get('/api/stats');
    const text = statsText(stats);
    setText(el('dl-stats-text'), text);
    el('dl-stats').title = statsTitle(stats);
    setHidden(el('dl-stats'), !text);
  } catch (error) {
    if (error.status === 404) statsAvailable = false;
    setHidden(el('dl-stats'), true);
  }
}

function watchStats(list) {
  const completed = (list || []).filter(record => record.status === 'completed').length;
  if (completed !== lastCompleted) {
    lastCompleted = completed;
    refreshStats();
  }
}

// ───────────── dışa / içe aktar ─────────────

async function exportList() {
  try {
    const data = await get('/api/downloads/export');
    const items = Array.isArray(data) ? data : (data?.items || []);
    if (!items.length) {
      toast('Dışa aktarılacak indirme yok.');
      return;
    }
    const blob = new Blob([JSON.stringify(items, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = h('a', { href: url, download: exportFileName(), hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast(`${items.length} indirme dışa aktarıldı. Çerez ve başlıklar dosyaya yazılmaz.`, { type: 'success' });
  } catch (error) {
    toastError(error);
  }
}

async function importFile(file) {
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    toast('Dosya çok büyük (en çok 5 MB).', { type: 'error' });
    return;
  }
  let parsed;
  try {
    parsed = importItems(await file.text());
  } catch {
    toast('Dosya okunamadı.', { type: 'error' });
    return;
  }
  const { items, skipped } = parsed;
  if (!items.length) {
    toast('Dosyada geçerli bir http(s) bağlantısı bulunamadı.', { type: 'error' });
    return;
  }
  const limited = items.slice(0, 500);
  const notes = [];
  if (skipped) notes.push(`${skipped} geçersiz ya da yinelenen satır atlandı.`);
  if (items.length > limited.length) notes.push(`Yalnızca ilk ${limited.length} tanesi eklenecek.`);
  const { ok, checked } = await confirmDialog({
    title: `${limited.length} indirme içe aktarılsın mı?`,
    message: [`${file.name} · indirmeler kuyruğa eklenir.`, ...notes].join(' '),
    checkbox: 'Hemen başlat',
    confirmLabel: 'İçe aktar',
  });
  if (!ok) return;
  try {
    const folder = await askFolder('İçe aktarılanlar nereye kaydedilsin?');
    if (folder === null) return;
    const result = await post('/api/downloads/import', { items: limited, start: checked, target_dir: folder,
      ask_folder: false });
    toast(bulkResultText(result, checked), { type: 'success' });
    tools.refreshSoon();
  } catch (error) {
    toastError(error);
  }
}

// ───────────── sürükle-bırak ve yapıştır ─────────────

function takeUrls(urls) {
  if (!urls.length) return false;
  if (urls.length === 1) {
    el('add-url').value = urls[0];
    tools.addFlow(urls[0]);
  } else {
    openBatchDialog({ text: urls.join('\n'), onCreated: () => tools.refreshSoon() });
  }
  return true;
}

function droppableLink(event) {
  const types = [...(event.dataTransfer?.types || [])];
  return !types.includes('Files') && (types.includes('text/uri-list') || types.includes('text/plain'));
}

function wireDragDrop() {
  const view = el('view-downloads');
  const overlay = el('dl-drop');
  let hideTimer = null;
  const show = () => {
    setHidden(overlay, false);
    clearTimeout(hideTimer);
    // dragover fires continuously while hovering; hide shortly after it stops.
    hideTimer = setTimeout(() => setHidden(overlay, true), 180);
  };
  view.addEventListener('dragover', event => {
    if (!droppableLink(event) || document.querySelector('dialog[open]')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'link';
    show();
  });
  view.addEventListener('drop', event => {
    if (!droppableLink(event)) return;
    event.preventDefault();
    clearTimeout(hideTimer);
    setHidden(overlay, true);
    const text = event.dataTransfer.getData('text/uri-list') || event.dataTransfer.getData('text/plain');
    if (!takeUrls(urlsFromText(text))) toast('Bırakılan içerikte http(s) bağlantısı yok.', { type: 'error' });
  });
}

function typingTarget(target) {
  return /^(INPUT|TEXTAREA|SELECT)$/.test(target?.tagName || '') || target?.isContentEditable;
}

function wireKeyboard() {
  // Ctrl+V anywhere on the downloads view (outside inputs) starts the add flow.
  document.addEventListener('paste', event => {
    if (state.view !== 'downloads' || typingTarget(event.target) || document.querySelector('dialog[open]')) return;
    const text = event.clipboardData?.getData('text/uri-list') || event.clipboardData?.getData('text') || '';
    const urls = urlsFromText(text);
    if (!urls.length) {
      if (text.trim()) toast('Panodaki metinde http(s) bağlantısı yok.', { type: 'error' });
      return;
    }
    event.preventDefault();
    takeUrls(urls);
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Delete' || event.ctrlKey || event.altKey || event.metaKey) return;
    if (state.view !== 'downloads' || typingTarget(event.target) || document.querySelector('dialog[open]')) return;
    if (event.target.closest?.('.menu')) return;
    event.preventDefault();
    tools.removeSelected();
  });
}

// ───────────── tamamlananları temizle ─────────────

async function clearFinished() {
  try {
    await post('/api/downloads/clear');
    state.downloads = state.downloads.filter(record => record.status !== 'completed' && record.status !== 'cancelled');
    toast('Tamamlanan indirmeler listeden kaldırıldı. Dosyalar yerinde duruyor.');
  } catch (error) {
    toastError(error);
  }
  tools.refreshSoon();
}

export function initDownloadsTools(callbacks) {
  tools = { ...tools, ...callbacks };
  el('dl-batch').addEventListener('click', () => openBatchDialog({ onCreated: () => tools.refreshSoon() }));
  el('dl-queue').addEventListener('click', toggleQueue);
  el('dl-scheduler').addEventListener('click', () => openSchedulerDialog());
  el('dl-export').addEventListener('click', exportList);
  const fileInput = el('dl-import-file');
  el('dl-import').addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', () => {
    const file = fileInput.files?.[0];
    fileInput.value = '';
    importFile(file);
  });
  el('dl-clear').addEventListener('click', clearFinished);
  wireDragDrop();
  wireKeyboard();

  on('downloads', list => {
    renderQueueButton();
    watchStats(list);
  });
  on('scheduler', () => {
    renderQueueButton();
    renderSchedule();
  });
  on('settings', renderSchedule);
  on('settings-saved', renderSchedule);
  renderQueueButton();
  renderSchedule();
  clearInterval(statsTimer);
  statsTimer = setInterval(() => { if (state.view === 'downloads' && !document.hidden) refreshStats(); }, 60000);
}
