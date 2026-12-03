// İndirmeler view: add bar, filters, keyed-diff list with segmented bars, footer, polling.
// Row actions live in downloads-actions.js; toolbar / drag & drop / paste / stats in downloads-tools.js.

import { get, post } from '../api.js';
import { byId, h, icon, setHidden, setIcon, setText } from '../dom.js';
import { initBulkStrip } from '../components/bulk-strip.js';
import { openChecksumDialog, syncChecksum } from '../components/checksum-dialog.js';
import { openDownloadDialog, prefetchProbe } from '../components/download-dialog.js';
import { openListDialog } from '../components/list-dialog.js';
import { extraLabels, groupText, listKind } from '../logic/media.js';
import { menuButton } from '../components/menu.js';
import { createSegbar } from '../components/segbar.js';
import { confirmDialog } from '../components/dialogs.js';
import { toast, toastError } from '../components/toast.js';
import { formatBytes, formatEta, formatPercent, formatSpeed } from '../format.js';
import {
  CATEGORIES, FAILED_STATUSES, SOURCE_LABELS, STATUS_FILTERS, UNFINISHED_STATUSES,
  actionable, arrange, categoryOf, countByCategory, displayName, filterDownloads, fragmentText, normalizeUrl, pollInterval,
  progressPercent, queueBadge, recordBadges, rowSignature, statusLabel, summarize,
} from '../logic/downloads.js';
import { markOffline, setBadge } from '../sidebar.js';
import { emit, state } from '../state.js';
import {
  ACTION_META, actionLabel, initRowActions, menuEntries, primaryAction, removeRecord, runAction, secondaryAction,
} from './downloads-actions.js';
import { initDownloadsTools } from './downloads-tools.js';

const filters = { category: 'all', status: 'all', query: '' };
const rows = new Map();
let pollTimer = null;
let inFlight = false;
let loaded = false;
let failedOnce = false;
let selectedId = null;
const chosen = new Set();        // ticked rows
let lastTicked = null;
const heads = new Map();         // section id → {el, count, all}

const STATUS_TONES = {
  queued: 'muted', probing: 'accent', downloading: 'accent', paused: 'warning', merging: 'accent',
  completed: 'success', failed: 'danger', cancelled: 'muted',
};

// ───────────────────────── list state ─────────────────────────

function replaceRecord(record) {
  if (!record || typeof record !== 'object' || !record.id) return;
  const index = state.downloads.findIndex(item => item.id === record.id);
  if (index >= 0) state.downloads[index] = record;
  else state.downloads.unshift(record);
  render();
}

function removeLocal(id) {
  state.downloads = state.downloads.filter(item => item.id !== id);
  if (selectedId === id) selectedId = null;
  render();
}

/** Scroll to a row and flash it (e.g. "Bu dosya zaten listede"). Clears filters that hide it. */
export function highlightRow(id) {
  if (!id) return;
  const record = state.downloads.find(item => item.id === id);
  if (record && !filterDownloads([record], filters).length) {
    filters.category = 'all';
    filters.status = 'all';
    filters.query = '';
    byId('downloads-search').value = '';
    syncFilterButtons();
    render();
  }
  const row = rows.get(id);
  if (!row) return;
  select(id);
  row.el.scrollIntoView({ block: 'center', behavior: 'smooth' });
  row.el.classList.remove('flash');
  void row.el.offsetWidth;   // restart the animation
  row.el.classList.add('flash');
  setTimeout(() => row.el.classList.remove('flash'), 2400);
}

function select(id) {
  selectedId = id;
  for (const [rowId, row] of rows) row.el.classList.toggle('selected', rowId === id);
}

// ───────────────────────── rows ─────────────────────────

function actionButton() {
  const button = h('button', { type: 'button', class: 'icon-btn' }, icon('pause'));
  button.addEventListener('click', () => {
    if (button.dataset.action && button._record) runAction(button._record, button.dataset.action);
  });
  return button;
}

function setAction(button, action, record) {
  button._record = record;
  setHidden(button, !action);
  if (!action) return;
  const label = actionLabel(action, record).replace('…', '');
  if (button.dataset.action !== action || button.title !== label) {
    button.dataset.action = action;
    setIcon(button.querySelector('svg'), ACTION_META[action].icon);
    button.setAttribute('aria-label', `${label}: ${displayName(record)}`);
    button.title = label;
    button.classList.toggle('danger', action === 'remove' || action === 'cancel');
  }
}

/** Shorten /home/<user>/… to ~/… for display. */
function shortPath(path) {
  return String(path).replace(/^\/home\/[^/]+(?=\/|$)/, '~').replace(/^[A-Za-z]:\\Users\\[^\\]+/, '~');
}

function createRow(record) {
  const row = { record, signature: '' };
  row.check = h('input', { type: 'checkbox', class: 'dl-check', 'aria-label': 'Seç' });
  row.check.addEventListener('click', event => tick(row.record.id, row.check.checked, event.shiftKey));
  row.icon = h('span', { class: 'file-icon' }, icon('other'));
  row.name = h('span', { class: 'dl-name' });
  row.tag = h('span', { class: 'tag', hidden: true });
  row.queue = h('span', { class: 'badge', dataset: { tone: 'accent' }, hidden: true });
  row.badges = h('span', { class: 'dl-badges' });
  row.group = h('span', { class: 'badge dl-badge-group', hidden: true });
  row.extras = h('span', { class: 'dl-badges dl-extras', hidden: true });
  row.bar = createSegbar();
  row.size = h('span', { class: 'dl-size' });
  row.conn = h('span', { class: 'dl-conn' });
  row.frags = h('span', { class: 'dl-frags', hidden: true });
  row.limit = h('span', { class: 'dl-limit', hidden: true });
  row.msg = h('span', { class: 'dl-msg' });
  row.where = h('span', { class: 'dl-where' });
  row.percent = h('span', { class: 'dl-percent' });
  row.speed = h('span', { class: 'dl-speed' });
  row.eta = h('span', { class: 'dl-eta' });
  row.pill = h('span', { class: 'status-pill' });
  row.primary = actionButton();
  row.secondary = actionButton();
  row.more = menuButton('Diğer işlemler', () => menuEntries(row.record));
  row.el = h('div', { class: 'dl-row', role: 'listitem', dataset: { id: record.id } },
    row.check, row.icon,
    h('div', { class: 'dl-main' },
      h('div', { class: 'dl-title' }, row.name, row.tag, row.group, row.queue, row.badges, row.extras),
      row.bar.el,
      h('div', { class: 'dl-meta' }, row.size, row.conn, row.frags, row.limit, row.where, row.msg)),
    h('div', { class: 'dl-stats' }, row.percent, row.speed, row.eta),
    row.pill,
    h('div', { class: 'dl-actions' }, row.primary, row.secondary, row.more));
  row.el.addEventListener('click', event => {
    if (event.target.closest('button, a, input')) return;
    if (event.ctrlKey || event.metaKey) tick(row.record.id, !chosen.has(row.record.id));
    else if (event.shiftKey) tick(row.record.id, true, true);
    select(row.record.id);
  });
  row.el.addEventListener('dblclick', event => {
    if (event.target.closest('button')) return;
    if (row.record.status === 'completed') runAction(row.record, 'open');
    else if (UNFINISHED_STATUSES.has(row.record.status)) runAction(row.record, 'window');
  });
  row.badges.addEventListener('click', event => {
    if (event.target.closest('[data-key="checksum"]')) openChecksumDialog(row.record);
  });
  return row;
}

function renderBadges(row, record) {
  const badges = recordBadges(record);
  row.badges.replaceChildren(...badges.map(badge => badge.key === 'checksum' && record.checksum?.status === 'done'
    ? h('button', { type: 'button', class: 'badge badge-btn', dataset: { tone: badge.tone, key: badge.key }, title: `${badge.title} — göster`, text: badge.text })
    : h('span', { class: 'badge', dataset: { tone: badge.tone, key: badge.key }, title: badge.title, text: badge.text })));
}

function speedTitle(record) {
  const parts = [];
  if (Number(record.average_speed_bps) > 0) parts.push(`Ortalama ${formatSpeed(record.average_speed_bps)}`);
  if (Number(record.elapsed_seconds) > 0) parts.push(`geçen süre ${formatEta(record.elapsed_seconds, '')}`);
  return parts.join(' · ');
}

function updateRow(row, record) {
  row.record = record;
  const signature = rowSignature(record);
  if (signature === row.signature) return;
  row.signature = signature;
  const status = record.status;
  const category = categoryOf(record);
  const name = displayName(record);
  row.el.dataset.status = status;
  row.el.dataset.queued = String(Boolean(record.in_queue));
  if (row.icon.dataset.category !== category) {
    row.icon.dataset.category = category;
    setIcon(row.icon.querySelector('svg'), category);
  }
  setText(row.name, name);
  row.name.title = record.saved_path || record.url || name;
  const group = groupText(record);
  // The list already says where it came from; the name needs the room.
  const tag = group ? '' : [SOURCE_LABELS[record.source], record.kind === 'media' ? 'Medya' : ''].filter(Boolean).join(' · ');
  setText(row.tag, tag);
  setHidden(row.tag, !row.tag.textContent);
  setText(row.group, group);
  row.group.title = group;
  setHidden(row.group, !group);
  const extras = status === 'completed' ? extraLabels(record) : [];
  row.extras.replaceChildren(...extras.map(item => h('span', { class: 'dl-extra', text: item.label, title: item.path || item.name })));
  setHidden(row.extras, !extras.length);
  setText(row.queue, group ? '' : queueBadge(record));
  setHidden(row.queue, !row.queue.textContent);
  renderBadges(row, record);
  row.bar.update(record);

  const total = Number(record.total_bytes) > 0 ? record.total_bytes : null;
  const done = record.downloaded_bytes || 0;
  setText(row.size, status === 'completed'
    ? formatBytes(total ?? done)
    : total ? `${formatBytes(done)} / ${formatBytes(total)}` : `${formatBytes(done)} / ?`);
  const running = status === 'downloading';
  const conns = Number(record.connections) || 0;
  const activeConns = Number(record.active_connections) || 0;
  setText(row.conn, conns > 0 && status !== 'completed'
    ? running && activeConns ? `${activeConns}/${conns} bağlantı` : `${conns} bağlantı`
    : '');
  row.conn.title = record.route_label ? `Ağ yolu: ${record.route_label}` : '';
  setHidden(row.conn, !row.conn.textContent);
  setText(row.frags, fragmentText(record));
  setHidden(row.frags, !row.frags.textContent);
  const limit = Number(record.speed_limit_kbps) || 0;
  setText(row.limit, limit > 0 && status !== 'completed' ? `≤ ${limit} KB/sn` : '');
  row.limit.title = 'Bu indirmeye özel hız sınırı';
  setHidden(row.limit, !row.limit.textContent);
  const folder = record.saved_path ? record.saved_path.replace(/[\\/][^\\/]*$/, '') : (record.target_dir || '');
  setText(row.where, folder ? `${status === 'completed' ? 'Kaydedildi' : 'Kaydedilecek yer'}: ${shortPath(folder)}` : '');
  row.where.title = record.saved_path || folder;
  setHidden(row.where, !folder);
  const message = record.awaiting_folder ? 'Kaydedilecek yeri seç; seçince indirme başlar.'
    : FAILED_STATUSES.has(status) ? (record.error || record.message)
    : status === 'merging' ? (record.message || 'Parçalar birleştiriliyor')
    : status === 'completed' ? '' : (record.message || '');
  setText(row.msg, message || '');
  row.msg.title = message || '';
  setHidden(row.msg, !message);
  row.msg.classList.toggle('danger', status === 'failed');
  row.msg.classList.toggle('dl-await', Boolean(record.awaiting_folder));

  const percent = progressPercent(record);
  setText(row.percent, percent === null ? '—' : formatPercent(percent));
  setText(row.speed, running ? formatSpeed(record.speed_bps) : '');
  setHidden(row.speed, !running);
  const eta = running ? formatEta(record.eta_seconds, '') : '';
  setText(row.eta, eta && eta !== 'Bitiyor' ? `${eta} kaldı` : eta);
  setHidden(row.eta, !row.eta.textContent);
  const statsTitle = [speedTitle(record), record.route_label ? `Ağ yolu: ${record.route_label}` : ''].filter(Boolean).join('\n');
  row.speed.parentElement.title = statsTitle;

  setText(row.pill, statusLabel(record));
  row.pill.dataset.tone = record.in_queue && status === 'paused' ? 'accent' : (STATUS_TONES[status] || 'muted');
  setAction(row.primary, primaryAction(record), record);
  setAction(row.secondary, secondaryAction(record), record);
}

// ───────────────────────── selection and section buttons ─────────────────────────

const BULK = {
  pause: ['Duraklat', 'pause'], resume: ['Devam et', 'play'], cancel: ['İptal', 'x'], retry: ['Yeniden dene', 'retry'],
  remove: ['Sil', 'trash'],
};
const DONE = { pause: 'duraklatıldı', resume: 'sürdürülüyor', cancel: 'iptal edildi', retry: 'yeniden sıraya alındı', remove: 'silindi' };

function shownOrder() {
  return arrange(filterDownloads(state.downloads, filters)).flatMap(part => part.records.map(record => record.id));
}

function tick(id, on, range = false) {
  const order = shownOrder();
  const from = range && lastTicked ? order.indexOf(lastTicked) : -1;
  const to = order.indexOf(id);
  const ids = from >= 0 && to >= 0 ? order.slice(Math.min(from, to), Math.max(from, to) + 1) : [id];
  for (const each of ids) {
    if (on) chosen.add(each);
    else chosen.delete(each);
  }
  lastTicked = id;
  render();
}

const recordsOf = ids => state.downloads.filter(record => ids.has(record.id));

async function bulk(action, records) {
  const ids = actionable(records, action);
  if (!ids.length) {
    toast('Seçilenlerde bu işlem yapılamıyor.');
    return;
  }
  let deleteFiles = false;
  if (action === 'remove' || (action === 'cancel' && ids.length > 1)) {
    const files = records.filter(record => record.saved_path).length;
    const { ok, checked } = await confirmDialog({
      title: action === 'remove' ? `${ids.length} kayıt silinsin mi?` : `${ids.length} indirme iptal edilsin mi?`,
      message: action === 'remove' ? 'Listeden kaldırılır; bitmemiş indirmeler durur.' : 'Yarım kalan parçalar silinir. İnen dosyalar kalır.',
      checkbox: action === 'remove' && files ? `İnen dosyaları da diskten sil (${files})` : '',
      confirmLabel: action === 'remove' ? 'Sil' : 'İptal et', danger: true,
    });
    if (!ok) return;
    deleteFiles = checked;
  }
  try {
    const result = await post('/api/downloads/bulk-action', { ids, action, delete_file: deleteFiles });
    if (action === 'remove') {
      const gone = new Set(ids);
      state.downloads = state.downloads.filter(record => !gone.has(record.id));
      chosen.clear();
      render();
    }
    toast(`${result.changed} indirme ${DONE[action]}.${result.files_deleted ? ` ${result.files_deleted} dosya silindi.` : ''}${result.failed ? ` ${result.failed} tanesinde olmadı.` : ''}`,
      { type: 'success' });
  } catch (error) {
    toastError(error);
  }
  refreshSoon();
}

function bulkButton(action, records, label = BULK[action][0]) {
  const node = h('button', { type: 'button', class: `btn btn-ghost btn-sm${action === 'remove' ? ' danger' : ''}`, dataset: { action } },
    icon(BULK[action][1]), h('span', { text: label }));
  node.addEventListener('click', () => bulk(action, records()));
  return node;
}

function sectionHead(part) {
  let head = heads.get(part.id);
  if (!head) {
    const own = () => arrange(filterDownloads(state.downloads, filters)).find(item => item.id === part.id)?.records || [];
    const all = h('input', { type: 'checkbox', class: 'dl-check', 'aria-label': `${part.label}: hepsini seç` });
    all.addEventListener('click', () => {
      for (const record of own()) {
        if (all.checked) chosen.add(record.id);
        else chosen.delete(record.id);
      }
      render();
    });
    const count = h('span', { class: 'count-pill' });
    const many = { pause: 'Hepsini duraklat', resume: 'Hepsini sürdür', cancel: 'Hepsini iptal et', retry: 'Hepsini yeniden dene', remove: 'Hepsini sil' };
    head = { all, count, el: h('div', { class: 'dl-section', role: 'presentation', dataset: { section: part.id } },
      all, h('h2', { text: part.label }), count, h('div', { class: 'dl-section-actions' }, ...part.actions.map(action => bulkButton(action, own, many[action])))) };
    heads.set(part.id, head);
  }
  setText(head.count, String(part.records.length));
  const ticked = part.records.filter(record => chosen.has(record.id)).length;
  head.all.checked = ticked === part.records.length;
  head.all.indeterminate = ticked > 0 && ticked < part.records.length;
  return head.el;
}

function renderSelection() {
  const bar = byId('dl-selection');
  const records = recordsOf(chosen);
  if (records.length !== chosen.size) {
    const alive = new Set(records.map(record => record.id));
    for (const id of chosen) if (!alive.has(id)) chosen.delete(id);
  }
  setHidden(bar, !chosen.size);
  byId('dl-list').classList.toggle('choosing', chosen.size > 0);
  if (!chosen.size) return;
  setText(byId('dl-selection-count'), `${chosen.size} seçili`);
  for (const button of byId('dl-selection-actions').children) {
    setHidden(button, !actionable(records, button.dataset.action).length);
  }
}

function initSelection() {
  byId('dl-selection-actions').replaceChildren(...['pause', 'resume', 'retry', 'cancel', 'remove'].map(action =>
    bulkButton(action, () => recordsOf(chosen))));
  byId('dl-selection-all').addEventListener('click', () => {
    for (const id of shownOrder()) chosen.add(id);
    render();
  });
  byId('dl-selection-none').addEventListener('click', () => {
    chosen.clear();
    render();
  });
}

// ───────────────────────── rendering ─────────────────────────

function syncFilterButtons() {
  for (const chip of byId('category-chips').children) chip.setAttribute('aria-pressed', String(chip.dataset.value === filters.category));
  for (const item of byId('status-filter').children) {
    const on = item.dataset.value === filters.status;
    item.setAttribute('aria-pressed', String(on));
    item.classList.toggle('active', on);
  }
}

function buildFilters() {
  const chips = byId('category-chips');
  chips.replaceChildren(...CATEGORIES.map(category => {
    const button = h('button', {
      type: 'button', class: 'chip', dataset: { value: category.id }, 'aria-pressed': String(category.id === filters.category),
    }, h('span', { text: category.label }), h('span', { class: 'chip-count', text: '0' }));
    button.addEventListener('click', () => {
      filters.category = category.id;
      syncFilterButtons();
      render();
    });
    return button;
  }));

  const statusGroup = byId('status-filter');
  statusGroup.replaceChildren(...STATUS_FILTERS.map(option => {
    const button = h('button', {
      type: 'button', dataset: { value: option.id }, 'aria-pressed': String(option.id === filters.status),
      class: option.id === filters.status ? 'active' : '', text: option.label,
    });
    button.addEventListener('click', () => {
      filters.status = option.id;
      syncFilterButtons();
      render();
    });
    return button;
  }));

  byId('downloads-search').addEventListener('input', event => {
    filters.query = event.target.value;
    render();
  });
}

function renderChips(counts) {
  for (const chip of byId('category-chips').children) {
    const count = counts[chip.dataset.value] || 0;
    setText(chip.querySelector('.chip-count'), String(count));
    // Hide empty categories (except "Tümü" and the selected one) to keep the bar calm.
    setHidden(chip, chip.dataset.value !== 'all' && chip.dataset.value !== filters.category && count === 0);
  }
}

export function render() {
  const list = byId('dl-list');
  const all = state.downloads;
  const visible = filterDownloads(all, filters);
  const keep = new Set(visible.map(record => record.id));
  for (const [id, row] of rows) {
    if (!keep.has(id)) {
      row.el.remove();
      rows.delete(id);
    }
  }
  let previous = null;
  const put = node => {
    const expected = previous ? previous.nextSibling : list.firstChild;
    if (node !== expected) list.insertBefore(node, expected);
    previous = node;
  };
  const parts = arrange(visible);
  const shown = new Set(parts.map(part => part.id));
  for (const [id, head] of heads) if (!shown.has(id)) head.el.remove();
  for (const part of parts) {
    put(sectionHead(part));
    for (const record of part.records) {
      let row = rows.get(record.id);
      if (!row) {
        row = createRow(record);
        row.el.classList.toggle('selected', record.id === selectedId);
        rows.set(record.id, row);
      }
      updateRow(row, record);
      row.check.checked = chosen.has(record.id);
      row.el.classList.toggle('ticked', chosen.has(record.id));
      put(row.el);
    }
  }
  renderSelection();

  const empty = loaded && visible.length === 0;
  setHidden(byId('dl-empty'), !empty);
  setHidden(list, empty);
  if (empty) {
    const filtered = all.length > 0;
    setText(byId('dl-empty-title'), filtered ? 'Bu filtreyle eşleşen indirme yok' : 'Henüz indirme yok');
    setText(byId('dl-empty-text'), filtered
      ? 'Başka bir kategori ya da durum seçebilir veya aramayı temizleyebilirsin.'
      : 'Yukarıya bir bağlantı yapıştır ya da buraya sürükleyip bırak. Tarayıcı uzantısı eklendiyse indirmeler buraya kendiliğinden gelir.');
  }

  renderChips(countByCategory(all));
  const summary = summarize(all);
  setText(byId('dl-total-speed'), formatSpeed(summary.speed, '0 B/sn'));
  setText(byId('dl-active-count'), `${summary.active} etkin`);
  setText(byId('dl-total-count'), `${summary.total} kayıt`);
  byId('dl-clear').disabled = summary.finished === 0;
  setBadge('downloads', summary.active);
}

// ───────────────────────── polling ─────────────────────────

async function refresh() {
  if (inFlight) return;
  inFlight = true;
  try {
    const data = await get('/api/downloads');
    state.downloads = Array.isArray(data) ? data : (data?.downloads || []);
    loaded = true;
    failedOnce = false;
    markOffline(false);
    render();
    syncChecksum(state.downloads);
    emit('downloads', state.downloads);
  } catch (error) {
    if (!failedOnce && error.status !== 404) {
      failedOnce = true;
      if (error.status === 0) markOffline(true);
      else toastError(error);
    }
    if (!loaded) {
      loaded = true;
      render();
    }
  } finally {
    inFlight = false;
  }
}

function schedule(delay) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    await refresh();
    schedule(pollInterval(state.downloads) * (document.hidden ? 3 : 1));
  }, delay);
}

export function refreshSoon() {
  schedule(150);
}

export function startDownloadsPolling() {
  schedule(0);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshSoon(); });
}

// ───────────────────────── add flow ─────────────────────────

/** Open "İndirme seçenekleri" for a URL (add bar, drag & drop, Ctrl+V). */
export function addFlow(url) {
  if (listKind(url)) {
    openListDialog(url, {
      onCreated: record => {
        byId('add-url').value = '';
        replaceRecord(record);
        refreshSoon();
      },
    });
    return;
  }
  openDownloadDialog(url, {
    onCreated: record => {
      byId('add-url').value = '';
      replaceRecord(record);
      refreshSoon();
      if (record?.id) setTimeout(() => highlightRow(record.id), 50);
    },
    onDuplicate: record => {
      byId('add-url').value = '';
      if (record?.id && !state.downloads.some(item => item.id === record.id)) replaceRecord(record);
      highlightRow(record?.id);
    },
  });
}

// ───────────────────────── view ─────────────────────────

export function initDownloadsView() {
  buildFilters();
  initRowActions({ replaceRecord, removeLocal, refreshSoon });
  byId('add-form').addEventListener('submit', event => {
    event.preventDefault();
    const input = byId('add-url');
    const url = normalizeUrl(input.value);
    if (!url) {
      toast('Geçerli bir http veya https bağlantısı yapıştır.', { type: 'error' });
      input.focus();
      return;
    }
    addFlow(url);
  });
  // Start reading qualities while the user is still about to press "Ekle".
  let prefetchTimer = 0;
  const prefetch = () => {
    clearTimeout(prefetchTimer);
    prefetchTimer = setTimeout(() => {
      const url = normalizeUrl(byId('add-url').value);
      if (url && !listKind(url)) prefetchProbe(url).catch(() => {});
    }, 250);
  };
  byId('add-url').addEventListener('input', prefetch);
  byId('add-url').addEventListener('paste', prefetch);
  initSelection();
  initBulkStrip({ refreshSoon });
  initDownloadsTools({
    addFlow,
    refreshSoon,
    removeSelected: () => {
      const record = state.downloads.find(item => item.id === selectedId);
      if (chosen.size) bulk('remove', recordsOf(chosen));
      else if (record && rows.has(record.id)) removeRecord(record);
    },
  });
  render();
}

export function showDownloadsView() {
  refreshSoon();
}

export function focusAddBar() {
  byId('add-url').focus();
}
