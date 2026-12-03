// Downloads view: progress of whole playlists / channels, the YouTube "not a bot" banner and
// "retry everything that failed".

import { enc, get, post } from '../api.js';
import { byId, h, setHidden, setText } from '../dom.js';
import { formatPercent, formatSpeed } from '../format.js';
import { UNFINISHED_STATUSES } from '../logic/downloads.js';
import { botText, groupBytes, groupCount, groupEta, groupStatus } from '../logic/group.js';
import { on, state, updateSettings } from '../state.js';
import { YOUTUBE_BROWSERS } from '../logic/settings.js';
import { confirmDialog } from './dialogs.js';
import { toast, toastError } from './toast.js';

const EVERY_MS = 1800;
const el = id => byId(id);
let refreshSoon = () => {};
let inFlight = false;
let again = 0;
const rows = new Map();

async function act(button, work) {
  button.disabled = true;
  try {
    await work();
    refreshSoon();
  } catch (error) {
    toastError(error);
  } finally {
    button.disabled = false;
  }
}

function button(text, title, work) {
  const node = h('button', { type: 'button', class: 'btn btn-ghost btn-sm', title, text });
  node.addEventListener('click', () => act(node, work));
  return node;
}

function createRow(id) {
  const row = { data: null };
  const call = action => post(`/api/downloads/groups/${enc(id)}/${action}`);
  row.name = h('strong', { class: 'grp-name' });
  row.info = h('div', { class: 'grp-info' });
  row.pill = h('span', { class: 'status-pill' });
  row.fill = h('div', { class: 'grp-fill' });
  row.toggle = button('Duraklat', '', () => call(row.toggle.dataset.action));
  row.retry = button('Hatalıları dene', 'Bu listede hata veren videoları yeniden sıraya al', () => call('retry'));
  row.window = button('Pencere', 'İlerlemeyi küçük pencerede göster', () => call('window'));
  row.cancel = button('İptal', 'Listenin kalanını iptal et', async () => {
    const { ok } = await confirmDialog({ title: 'Liste iptal edilsin mi?', danger: true, confirmLabel: 'Kalanı iptal et',
      message: 'İnen videolar kalır; sıradakiler ve inmekte olanlar iptal edilir.' });
    if (ok) await call('cancel');
  });
  row.el = h('div', { class: 'grp', role: 'listitem' },
    h('div', { class: 'grp-head' }, row.name, row.pill,
      h('div', { class: 'grp-actions' }, row.window, row.retry, row.toggle, row.cancel)),
    row.info, h('div', { class: 'grp-bar' }, row.fill));
  return row;
}

function renderGroups(groups) {
  const shown = groups.filter(group => group.status === 'active' || group.status === 'paused' || group.status === 'failed').slice(0, 5);
  const keep = new Set(shown.map(group => group.id));
  for (const [id, row] of rows) if (!keep.has(id)) { row.el.remove(); rows.delete(id); }
  for (const group of shown) {
    let row = rows.get(group.id);
    if (!row) {
      row = createRow(group.id);
      rows.set(group.id, row);
      el('grp-list').append(row.el);
    }
    const active = group.counts.running + group.counts.waiting > 0;
    const status = groupStatus(group);
    setText(row.name, group.title);
    row.name.title = `${group.title}\n${group.folder}`;
    setText(row.pill, status.text);
    row.pill.dataset.tone = status.tone;
    setText(row.info, [formatPercent(group.percent), groupCount(group), groupBytes(group),
      group.speed_bps > 0 ? formatSpeed(group.speed_bps) : '', groupEta(group),
      group.counts.failed ? `${group.counts.failed} hata` : ''].filter(Boolean).join(' · '));
    row.fill.style.width = `${Math.max(0, Math.min(100, group.percent))}%`;
    setText(row.toggle, active ? 'Duraklat' : 'Devam et');
    row.toggle.dataset.action = active ? 'pause' : 'resume';
    setHidden(row.toggle, !active && !group.counts.paused);
    setHidden(row.cancel, !active && !group.counts.paused);
    setHidden(row.retry, !group.counts.failed);
  }
  setHidden(el('grp-list'), !shown.length);
}

function renderBot(status) {
  const show = Boolean(status && ((status.blocked && status.waiting) || status.failed));
  setHidden(el('bot-banner'), !show);
  if (!show) return;
  setText(el('bot-title'), status.blocked && status.waiting
    ? `YouTube doğrulama istiyor: ${status.waiting} video sırada bekliyor`
    : `${status.failed} video “bot değilim” doğrulamasına takılmış`);
  setText(el('bot-info'), status.blocked && status.waiting ? botText(status.wait_seconds)
    : 'VPN sunucusunu değiştirdiysen ya da aşağıdan oturumunu seçtiysen yeniden dene.');
  const select = el('bot-browser');
  if (document.activeElement !== select) select.value = status.browser || 'none';
}

async function refresh() {
  const records = state.downloads;
  const lists = records.some(record => record.group && (UNFINISHED_STATUSES.has(record.status)));
  const bot = records.some(record => record.waiting_for === 'bot' || (record.status === 'failed' && /bot değilim/.test(record.error || '')));
  const failed = records.filter(record => record.status === 'failed').length;
  setHidden(el('dl-retry-all'), !failed);
  setText(el('dl-retry-count'), String(failed));
  if (!lists) renderGroups([]);
  if (!bot) renderBot(null);
  if ((!lists && !bot) || inFlight || Date.now() < again) return;
  inFlight = true;
  again = Date.now() + EVERY_MS;
  try {
    const [groups, status] = await Promise.all([lists ? get('/api/downloads/groups') : [], bot ? get('/api/youtube') : null]);
    renderGroups(groups);
    renderBot(status);
  } catch { /* the list itself reports connection problems */ } finally {
    inFlight = false;
  }
}

export function initBulkStrip(hooks) {
  refreshSoon = hooks.refreshSoon;
  el('bot-browser').replaceChildren(...YOUTUBE_BROWSERS.map(item => h('option', { value: item.id, text: item.label })));
  el('bot-browser').addEventListener('change', event => {
    updateSettings({ download: { youtube_browser: event.target.value } });
    toast(event.target.value === 'none' ? 'YouTube oturumsuz okunacak.' : 'YouTube, seçtiğin tarayıcıdaki oturumunla okunacak.', { type: 'success' });
  });
  el('bot-retry').addEventListener('click', () => act(el('bot-retry'), async () => {
    again = 0;
    await post('/api/youtube/retry');
    toast('Yeniden deneniyor: önce tek video, sonra hepsi.', { type: 'success' });
  }));
  el('bot-verify').addEventListener('click', () => act(el('bot-verify'), async () => {
    const result = await post('/api/youtube/verify');
    toast(result.opened ? 'YouTube tarayıcında açıldı. Doğrulama çıkarsa tamamla, sonra “Şimdi dene”ye bas.' : 'Tarayıcı açılamadı.');
  }));
  el('dl-retry-all').addEventListener('click', () => act(el('dl-retry-all'), async () => {
    const result = await post('/api/downloads/retry-failed');
    toast(`${result.changed} indirme yeniden sıraya alındı.`, { type: 'success' });
  }));
  on('downloads', refresh);
}
