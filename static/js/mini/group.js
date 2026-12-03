// Whole-list progress (/mini?group=… or /mini?collection=…): reading the list, choosing the
// folder, then how much of it is here, what is downloading now and what failed.

import { enc, get, post } from '../api.js';
import { byId, h, setHidden, setText } from '../dom.js';
import { formatPercent, formatSpeed } from '../format.js';
import {
  botText, currentLine, groupBytes, groupChips, groupCount, groupEta, groupStatus, groupTitle, groupWindowTitle,
} from '../logic/group.js';
import { startConfirm } from './confirm.js';
import { closeWindow, setOffline, settings, shortFolder, showMessage, showScreen, toast } from './shared.js';

const BUSY = new Set(['folder', 'listing', 'queueing']);
const AUTO_CLOSE_MS = 6000;

export function startGroup({ group = '', collection = '' }) {
  const el = {};
  for (const id of ['title', 'sub', 'pill', 'pct', 'bytes', 'speed', 'eta', 'bar', 'fill', 'chips', 'bot', 'bot-text', 'bot-now',
    'stage', 'stage-text', 'live', 'current', 'errors', 'errors-box', 'folder', 'error', 'hide', 'reveal', 'retry', 'cancel',
    'toggle', 'actions', 'confirm', 'confirm-no', 'confirm-yes']) el[id] = byId(`gr-${id}`);
  let groups = group ? [group] : [];
  let progress = null;
  let timer = null;
  let closing = false;
  let sawActive = false;
  let asking = false;

  function renderStage(job) {
    setHidden(el.stage, false);
    setHidden(el.live, true);
    setText(el.title, job.title || 'Liste hazırlanıyor');
    setText(el.sub, job.count ? `${job.count} öğe bulundu` : 'Liste okunuyor');
    setText(el['stage-text'], job.message || 'Liste okunuyor…');
    setText(el.pill, job.status === 'folder' ? 'Klasör bekleniyor' : 'Hazırlanıyor');
    el.pill.dataset.tone = 'accent';
    document.title = `${job.title || 'Liste'} · hazırlanıyor`;
    el.actions.dataset.stage = 'true';
  }

  function render(data) {
    progress = data;
    setHidden(el.stage, true);
    setHidden(el.live, false);
    delete el.actions.dataset.stage;
    const status = groupStatus(data);
    setText(el.title, groupTitle(data));
    el.title.title = groupTitle(data);
    setText(el.sub, groupCount(data));
    setText(el.pill, status.text);
    el.pill.dataset.tone = status.tone;
    setText(el.pct, formatPercent(data.percent));
    setText(el.bytes, groupBytes(data));
    setText(el.speed, data.speed_bps > 0 ? formatSpeed(data.speed_bps) : '');
    setText(el.eta, groupEta(data));
    el.fill.style.width = `${Math.max(0, Math.min(100, data.percent))}%`;
    el.bar.setAttribute('aria-valuenow', String(Math.round(data.percent)));
    el.chips.replaceChildren(...groupChips(data).map(chip => h('span', { class: 'gr-chip', dataset: { tone: chip.tone }, text: chip.text })));
    const bot = data.waiting_for === 'bot';
    setHidden(el.bot, !bot);
    if (bot) setText(el['bot-text'], botText(data.bot_wait_seconds));
    el.current.replaceChildren(...data.current.map(item => h('li', { class: 'gr-item' },
      h('span', { class: 'gr-item-name', text: item.filename, title: item.filename }),
      h('span', { class: 'gr-item-info', text: currentLine(item) }))));
    setHidden(el.current, !data.current.length);
    setHidden(el['errors-box'], !data.errors.length);
    el.errors.replaceChildren(...data.errors.map(item => h('li', { class: 'gr-item' },
      h('span', { class: 'gr-item-name', text: item.filename, title: item.filename }),
      h('span', { class: 'gr-item-info', text: item.error, title: item.error }))));
    setText(el.folder, shortFolder(data.folder));
    el.folder.title = data.folder;
    const counts = data.counts;
    const active = counts.running + counts.waiting > 0;
    setText(el.toggle.querySelector('span'), active ? 'Duraklat' : 'Devam et');
    el.toggle.dataset.action = active ? 'pause' : 'resume';
    setHidden(el.toggle, !active && !counts.paused);
    setHidden(el.cancel, !active && !counts.paused);
    setHidden(el.retry, !counts.failed);
    document.title = groupWindowTitle(data);
    if (data.status === 'active') sawActive = true;
    if (data.status === 'completed' && sawActive && settings()?.ui?.close_window_on_complete && !closing) {
      closing = true;
      setTimeout(closeWindow, AUTO_CLOSE_MS);
    }
  }

  async function load() {
    if (collection) {
      const job = await get(`/api/collections/${enc(collection)}`);
      groups = job.groups || [];
      if (job.status === 'confirm') {
        if (!asking) startConfirm(job, { onAnswer: () => { asking = false; tick(); } });
        asking = true;
        return true;
      }
      if (asking && job.status === 'cancelled') return showEnd('İndirme başlamadı', job.message);
      asking = false;
      if (job.progress) render(job.progress);
      if (job.status === 'failed' || (job.status === 'cancelled' && !job.progress)) {
        if (job.progress) setText(el.error, job.message);
        else return showEnd(job.status === 'failed' ? 'Liste indirilemedi' : 'İndirme başlamadı', job.message);
      } else if (!job.progress && BUSY.has(job.status)) renderStage(job);
      else if (!job.progress) return showEnd('İndirilecek yeni bir şey yok', job.message);
      if (job.progress && job.status === 'done') setText(el.error, '');
    } else {
      render(await get(`/api/downloads/groups/${enc(group)}`));
    }
    showScreen('screen-group');
    return true;
  }

  function showEnd(title, text) {
    document.title = title;
    showMessage(title, text);
    return false;
  }

  async function tick() {
    clearTimeout(timer);
    let next = true;
    try {
      next = await load();
      setOffline(false);
    } catch (error) {
      if (error?.status === 404) {
        showEnd(progress ? 'Liste kaldırıldı' : 'Liste bulunamadı', 'Bu liste indirmelerden kaldırılmış ya da MultiTool yeniden başlatılmış olabilir.');
        return;
      }
      setOffline(true);
    }
    if (next !== false) timer = setTimeout(tick, document.hidden ? 3000 : progress && progress.status !== 'active' ? 2500 : 1000);
  }

  async function act(button, work) {
    button.disabled = true;
    try {
      await work();
      await tick();
    } catch (error) {
      toast(error.message || 'İşlem yapılamadı.');
    } finally {
      button.disabled = false;
    }
  }
  const all = action => Promise.all(groups.map(id => post(`/api/downloads/groups/${enc(id)}/${action}`)));
  const confirmCancel = on => {
    setHidden(el.actions, on);
    setHidden(el.confirm, !on);
    if (on) el['confirm-no'].focus();
  };

  el.toggle.addEventListener('click', () => act(el.toggle, () => all(el.toggle.dataset.action)));
  el.retry.addEventListener('click', () => act(el.retry, () => all('retry')));
  el['bot-now'].addEventListener('click', () => act(el['bot-now'], () => post('/api/youtube/retry')));
  el.reveal.addEventListener('click', () => act(el.reveal, () => post(`/api/downloads/groups/${enc(groups[0])}/reveal`)));
  el.cancel.addEventListener('click', () => confirmCancel(true));
  el['confirm-no'].addEventListener('click', () => confirmCancel(false));
  el['confirm-yes'].addEventListener('click', () => act(el['confirm-yes'], async () => {
    await all('cancel');
    confirmCancel(false);
  }));
  el.hide.addEventListener('click', closeWindow);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !byId('screen-group').hidden) {
      if (el.confirm.hidden) closeWindow();
      else confirmCancel(false);
    }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  tick();
}
