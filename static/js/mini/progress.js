// Progress mode (/mini?id=…): polls one download, renders the live view, the error state
// and the "İndirme tamamlandı" view, and drives pause/resume/cancel/limit/checksum.

import { enc, get, post } from '../api.js';
import { byId, copyText, debounce, setHidden, setIcon, setText } from '../dom.js';
import { formatBytes, formatEta, formatSpeed } from '../format.js';
import { categoryOf, displayName } from '../logic/downloads.js';
import { createSpeedGraph } from './graph.js';
import {
  averageSpeed, categoryLabel, connectionCounts, elapsedSeconds, formatElapsed, formatRangeMB,
  fragmentInfo, heroPercent, hostOf, looksExpired, parseLimit, pollDelay, remainingSeconds,
  resumableText, segmentRows, statusLabel, statusTone, windowTitle,
} from './logic.js';
import { createSegbar } from './segbar.js';
import { createFolderView } from './folder.js';
import {
  closeWindow, flashCopied, setOffline, settings, showMessage, showScreen, toast, updateSettings,
} from './shared.js';

const NETWORK_EVERY_MS = 10_000;
const AUTO_CLOSE_MS = 4000;
const LIVE = new Set(['queued', 'probing', 'downloading', 'merging']);
const CHECKSUM_NAMES = { md5: 'MD5', sha1: 'SHA-1', sha256: 'SHA-256' };

export function startProgress(id, { note = '' } = {}) {
  const el = {
    screen: byId('screen-progress'),
    icon: byId('p-icon'), name: byId('p-name'), host: byId('p-host'), cat: byId('p-cat'),
    frag: byId('p-frag'), status: byId('p-status'), note: byId('p-note'), noteText: byId('p-note-text'),
    pct: byId('p-pct'), bytes: byId('p-bytes'), speed: byId('p-speed'), eta: byId('p-eta'),
    error: byId('p-error'), errorText: byId('p-error-text'), errorHint: byId('p-error-hint'),
    graph: byId('p-graph'), conns: byId('p-conns'),
    connsToggle: byId('conns-toggle'), connsPanel: byId('conns-panel'), connsCount: byId('conns-count'),
    connsBody: byId('conns-body'), connsEmpty: byId('conns-empty'),
    actions: byId('p-actions'), confirm: byId('p-confirm'),
    limit: byId('p-limit'), limitToggle: byId('limit-toggle'), limitValue: byId('limit-value'),
    btnHide: byId('btn-hide'), btnCancel: byId('btn-cancel'), btnCopyPage: byId('btn-copy-page'), btnToggle: byId('btn-toggle'),
    stat: {
      size: byId('s-size'), done: byId('s-done'), avg: byId('s-avg'), conn: byId('s-conn'),
      eta: byId('s-eta'), elapsed: byId('s-elapsed'), speed: byId('s-speed'), resume: byId('s-resume'),
      route: byId('s-route'), dir: byId('s-dir'),
    },
  };
  const segbar = createSegbar(byId('p-bar'), byId('p-bar-layer'));
  const graph = createSpeedGraph(byId('g-canvas'), {
    current: byId('g-current'), peak: byId('g-peak'), max: byId('g-max'), empty: byId('g-empty'),
  });
  const done = createDoneView(id);
  const folderView = createFolderView(id);

  let record = null;
  let offline = false;
  let timer = null;
  let inflight = false;
  let again = false;
  let stopped = false;
  let networkLabel = '';
  let limitHoldUntil = 0;
  let busy = false;

  if (note) {
    setText(el.noteText, note);
    setHidden(el.note, false);
  }

  /* ───────────── polling ───────────── */

  async function tick() {
    if (stopped) return;
    if (inflight) { again = true; return; }
    inflight = true;
    clearTimeout(timer);
    try {
      const next = await get(`/api/downloads/${enc(id)}`);
      offline = false;
      setOffline(false);
      render(next);
    } catch (error) {
      if (error?.status === 404) {
        stopped = true;
        document.title = 'İndirme bulunamadı';
        showMessage('İndirme bulunamadı', 'Bu indirme listeden kaldırılmış olabilir.');
        return;
      }
      offline = error?.status === 0 || error?.status >= 500;
      setOffline(offline);
      if (!record) {
        setText(byId('loading-text'), "MultiTool'a bağlanılamıyor — yeniden deneniyor…");
      }
    } finally {
      inflight = false;
    }
    if (stopped) return;
    if (again) { again = false; tick(); return; }
    timer = setTimeout(tick, pollDelay(record, { offline }));
  }

  async function refreshNetwork() {
    try {
      const net = await get('/api/network');
      networkLabel = net?.mode === 'offline' ? 'Çevrimdışı' : (net?.label || '');
      if (record) renderRoute(record);
    } catch { /* offline: keep the last label */ }
  }

  /* ───────────── rendering ───────────── */

  function render(next) {
    const previous = record;
    record = next;
    if (next.awaiting_folder && next.status === 'paused') {
      folderView.render(next);
      return;
    }
    if (next.status === 'completed') {
      showScreen('screen-done');
      done.render(next, { sawUnfinished: Boolean(previous && previous.status !== 'completed') || done.sawUnfinished });
      document.title = windowTitle(next, displayName(next));
      return;
    }
    done.sawUnfinished = true;
    if (el.screen.hidden) {
      showScreen('screen-progress');
      graph.draw();
    }
    renderProgress(next);
  }

  function renderProgress(r) {
    const name = displayName(r);
    const category = categoryOf(r);
    document.title = windowTitle(r, name);
    el.screen.dataset.status = r.status;

    setText(el.name, name);
    el.name.title = name;
    el.icon.dataset.cat = category;
    setIcon(el.icon.querySelector('svg'), category);
    const host = hostOf(r.url) || hostOf(r.page_url);
    setText(el.host, host);
    el.host.title = r.url || '';
    setText(el.cat, categoryLabel(category));
    const frag = fragmentInfo(r);
    setHidden(el.frag, !frag);
    if (frag) setText(el.frag, frag.text);

    setText(el.status, statusLabel(r));
    el.status.dataset.tone = statusTone(r);

    // Hero.
    const pct = heroPercent(r);
    setText(el.pct, pct ?? (r.downloaded_bytes ? formatBytes(r.downloaded_bytes) : '—'));
    const total = Number(r.total_bytes) > 0 ? formatBytes(r.total_bytes) : 'boyut bilinmiyor';
    setText(el.bytes, `${formatBytes(r.downloaded_bytes || 0)} / ${total}`);
    const eta = remainingSeconds(r);
    switch (r.status) {
      case 'downloading':
        setText(el.speed, formatSpeed(r.speed_bps || 0));
        setText(el.eta, eta === null ? 'Kalan süre hesaplanıyor' : `${formatEta(eta)} kaldı`);
        break;
      case 'paused':
        setText(el.speed, r.in_queue ? 'Kuyrukta' : 'Duraklatıldı');
        setText(el.eta, r.message || (r.in_queue ? 'Sırası gelince başlayacak' : 'Devam etmek için Boşluk'));
        break;
      case 'queued':
      case 'probing':
        setText(el.speed, statusLabel(r));
        setText(el.eta, r.message || 'Başlaması bekleniyor');
        break;
      case 'merging':
        setText(el.speed, 'Birleştiriliyor');
        setText(el.eta, r.message || 'Görüntü ve ses birleştiriliyor');
        break;
      default:
        setText(el.speed, statusLabel(r));
        setText(el.eta, '');
    }
    segbar.update(r);

    // Error state.
    const failed = r.status === 'failed' || r.status === 'cancelled';
    setHidden(el.error, !failed);
    if (failed) {
      el.error.querySelector('strong').textContent = r.status === 'cancelled' ? 'İndirme iptal edildi' : 'İndirme durdu';
      setText(el.errorText, r.status === 'cancelled' ? 'Yeniden başlatmak için "Yeniden dene".' : (r.error || r.message || 'Bilinmeyen bir hata oluştu.'));
      setHidden(el.errorHint, r.status !== 'failed' || !(looksExpired(r) || r.page_url));
    }
    setHidden(el.graph, failed);

    // Stats.
    const now = Date.now();
    setText(el.stat.size, Number(r.total_bytes) > 0 ? formatBytes(r.total_bytes) : 'Bilinmiyor');
    setText(el.stat.done, formatBytes(r.downloaded_bytes || 0));
    setText(el.stat.speed, r.status === 'downloading' ? formatSpeed(r.speed_bps || 0) : '—');
    setText(el.stat.avg, formatSpeed(averageSpeed(r, now)));
    setText(el.stat.eta, r.status === 'downloading' ? formatEta(eta) : '—');
    setText(el.stat.elapsed, formatElapsed(elapsedSeconds(r, now)));
    const conns = connectionCounts(r);
    setText(el.stat.conn, conns.text);
    const resumable = resumableText(r);
    setText(el.stat.resume, resumable);
    el.stat.resume.className = resumable === 'Evet' ? 'yes' : resumable === 'Hayır' ? 'no' : '';
    renderRoute(r);
    const dir = r.target_dir || settings()?.download?.folder || 'İndirilenler';
    setText(el.stat.dir, dir);
    el.stat.dir.title = dir;

    // Graph: one sample per poll while it is live; a paused download drops to zero.
    if (r.status === 'downloading') graph.add(r.speed_bps || 0);
    else if (LIVE.has(r.status) || r.status === 'paused') graph.add(0);

    renderConnections(r);
    renderFooter(r, failed);
  }

  function renderRoute(r) {
    const route = r.route_label || networkLabel || '—';
    setText(el.stat.route, route);
    el.stat.route.title = route;
  }

  function renderConnections(r) {
    const rows = segmentRows(r);
    const active = rows.filter(row => row.state === 'active').length;
    const finished = rows.filter(row => row.state === 'done').length;
    setHidden(el.conns, !rows.length && Boolean(fragmentInfo(r)));
    setText(el.connsCount, rows.length ? `${active} etkin · ${finished}/${rows.length} bitti` : '');
    if (el.connsPanel.hidden) return;
    setHidden(el.connsEmpty, rows.length > 0);
    const body = el.connsBody;
    while (body.children.length < rows.length) body.append(makeRow());
    while (body.children.length > rows.length) body.lastElementChild.remove();
    rows.forEach((row, i) => {
      const cells = body.children[i].children;
      setText(cells[0], row.index);
      setText(cells[1], formatRangeMB(row.start, row.end));
      setText(cells[2].lastChild, formatBytes(row.done));
      cells[2].firstChild.firstChild.style.width = `${(row.ratio * 100).toFixed(1)}%`;
      setText(cells[3], `%${Math.floor(row.ratio * 100)}`);
      setText(cells[4], row.speed ? formatSpeed(row.speed) : '—');
      const state = cells[5].firstChild;
      state.dataset.state = row.state;
      setText(state, row.stateLabel);
    });
  }

  function makeRow() {
    const tr = document.createElement('tr');
    for (let i = 0; i < 6; i += 1) tr.append(document.createElement('td'));
    const bar = document.createElement('span');
    bar.className = 'mini-bar';
    bar.append(document.createElement('i'));
    tr.children[2].append(bar, document.createTextNode(''));
    tr.children[3].className = 'num';
    tr.children[4].className = 'num';
    const state = document.createElement('span');
    state.className = 'seg-state';
    tr.children[5].append(state);
    return tr;
  }

  function renderFooter(r, failed) {
    const toggleLabel = el.btnToggle.querySelector('span');
    const toggleIcon = el.btnToggle.querySelector('svg');
    if (failed) {
      setText(toggleLabel, 'Yeniden dene');
      setIcon(toggleIcon, 'retry');
    } else if (r.status === 'paused') {
      setText(toggleLabel, 'Devam');
      setIcon(toggleIcon, 'play');
    } else {
      setText(toggleLabel, 'Duraklat');
      setIcon(toggleIcon, 'pause');
    }
    el.btnToggle.disabled = busy || r.status === 'merging';
    setHidden(el.btnCancel, failed);
    setHidden(el.btnCopyPage, !(r.status === 'failed' && r.page_url));
    setHidden(el.limit, failed);
    if (failed && !el.confirm.hidden) closeConfirm();

    if (Date.now() > limitHoldUntil && document.activeElement !== el.limitValue) {
      const limit = Number(r.speed_limit_kbps) || 0;
      el.limitToggle.checked = limit > 0;
      el.limitValue.disabled = limit <= 0;
      if (limit > 0) el.limitValue.value = String(limit);
      el.limitValue.classList.remove('invalid');
    }
  }

  /* ───────────── actions ───────────── */

  async function action(path, body) {
    busy = true;
    el.btnToggle.disabled = true;
    try {
      await post(`/api/downloads/${enc(id)}/${path}`, body);
      return true;
    } catch (error) {
      toast(error.message || 'İşlem tamamlanamadı.');
      return false;
    } finally {
      busy = false;
      tick();
    }
  }

  function togglePause() {
    if (!record || busy) return;
    const s = record.status;
    if (s === 'failed' || s === 'cancelled') {
      graph.reset();
      action('retry');
    } else if (s === 'paused') action('resume');
    else if (s !== 'merging') action('pause');
  }

  function openConfirm() {
    setHidden(el.actions, true);
    setHidden(el.confirm, false);
    byId('confirm-no').focus();
  }

  function closeConfirm() {
    setHidden(el.confirm, true);
    setHidden(el.actions, false);
  }

  async function sendLimit(kbps) {
    limitHoldUntil = Date.now() + 2500;
    try {
      await post(`/api/downloads/${enc(id)}/limit`, { speed_limit_kbps: kbps });
      toast(kbps ? `Hız sınırı: ${formatSpeed(kbps * 1024)}` : 'Hız sınırı kaldırıldı');
    } catch (error) {
      toast(error.message || 'Hız sınırı ayarlanamadı.');
    }
  }

  const limitChanged = debounce(() => {
    if (!el.limitToggle.checked) return;
    const kbps = parseLimit(el.limitValue.value);
    el.limitValue.classList.toggle('invalid', kbps === null);
    if (kbps !== null) sendLimit(kbps);
  }, 700);

  el.btnToggle.addEventListener('click', togglePause);
  el.btnHide.addEventListener('click', closeWindow);
  el.btnCancel.addEventListener('click', openConfirm);
  byId('confirm-no').addEventListener('click', () => { closeConfirm(); el.btnCancel.focus(); });
  byId('confirm-yes').addEventListener('click', async () => {
    closeConfirm();
    await action('cancel');
  });
  el.btnCopyPage.addEventListener('click', async () => {
    if (!record?.page_url) return;
    const ok = await copyText(record.page_url);
    toast(ok ? 'Sayfa adresi kopyalandı — tarayıcıda açıp indirmeyi yeniden başlat.' : 'Adres kopyalanamadı.', 4000);
  });
  el.connsToggle.addEventListener('click', () => {
    const open = el.connsPanel.hidden;
    el.connsToggle.setAttribute('aria-expanded', String(open));
    setHidden(el.connsPanel, !open);
    if (record) renderConnections(record);
    if (open) requestAnimationFrame(() => el.conns.scrollIntoView({ block: 'nearest', behavior: 'smooth' }));
  });
  el.limitToggle.addEventListener('change', () => {
    const on = el.limitToggle.checked;
    el.limitValue.disabled = !on;
    el.limitValue.classList.remove('invalid');
    if (on) {
      const kbps = parseLimit(el.limitValue.value) || 1024;
      el.limitValue.value = String(kbps);
      el.limitValue.focus();
      el.limitValue.select();
      sendLimit(kbps);
    } else {
      sendLimit(0);
    }
  });
  el.limitValue.addEventListener('input', () => { limitHoldUntil = Date.now() + 2500; limitChanged(); });
  el.limitValue.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); el.limitValue.blur(); }
  });

  document.addEventListener('keydown', event => {
    if (stopped || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    const typing = target instanceof HTMLInputElement || target instanceof HTMLSelectElement;
    if (event.key === 'Escape') {
      if (done.closeMenu()) return;
      if (!el.confirm.hidden) { closeConfirm(); return; }
      if (typing && target !== el.limitToggle) { target.blur(); return; }
      closeWindow();
      return;
    }
    if ((event.key === ' ' || event.code === 'Space') && !typing && !(target instanceof HTMLButtonElement)) {
      if (!byId('screen-progress').hidden) {
        event.preventDefault();
        togglePause();
      }
    }
  });

  setText(byId('loading-text'), 'İndirme bilgisi alınıyor…');
  tick();
  refreshNetwork();
  setInterval(refreshNetwork, NETWORK_EVERY_MS);
}

/* ───────────────────────── completed view ───────────────────────── */

function createDoneView(id) {
  const el = {
    name: byId('d-name'), size: byId('d-size'), time: byId('d-time'), avg: byId('d-avg'), path: byId('d-path'),
    checksum: byId('d-checksum'), checksumAlgo: byId('d-checksum-algo'), checksumValue: byId('d-checksum-value'),
    checksumCopy: byId('d-checksum-copy'), checksumBtn: byId('d-checksum-btn'), checksumMenu: byId('d-checksum-menu'),
    scan: byId('d-scan'), scanText: byId('d-scan-text'),
    autoclose: byId('d-autoclose'), countdown: byId('d-countdown'), countdownText: byId('d-countdown-text'),
    countdownRing: byId('d-countdown-ring'),
    open: byId('d-open'), reveal: byId('d-reveal'), close: byId('d-close'),
  };
  let record = null;
  let firstRender = true;
  let requestedAlgo = '';
  let countdown = null;
  let countdownUsed = false;

  const view = {
    sawUnfinished: false,
    render(r, { sawUnfinished }) {
      record = r;
      const name = displayName(r);
      setText(el.name, name);
      el.name.title = name;
      setText(el.size, formatBytes(r.total_bytes || r.downloaded_bytes));
      setText(el.time, formatElapsed(elapsedSeconds(r)));
      setText(el.avg, formatSpeed(averageSpeed(r)));
      const path = r.saved_path || r.target_dir || '—';
      setText(el.path, path);
      el.path.title = path;
      renderChecksum(r);
      renderScan(r);
      el.autoclose.checked = Boolean(settings()?.ui?.close_window_on_complete);
      if (firstRender) {
        firstRender = false;
        el.open.focus({ preventScroll: true });
        if (sawUnfinished && el.autoclose.checked) startCountdown();
      }
    },
    closeMenu() {
      if (el.checksumMenu.hidden) return false;
      toggleMenu(false);
      return true;
    },
  };

  function renderChecksum(r) {
    const c = r.checksum;
    const algo = c?.algo || requestedAlgo;
    if (!algo) { setHidden(el.checksum, true); return; }
    setHidden(el.checksum, false);
    setText(el.checksumAlgo, CHECKSUM_NAMES[algo] || algo.toUpperCase());
    let text;
    let ready = false;
    if (!c || c.algo !== algo || c.status === 'running') text = 'Hesaplanıyor…';
    else if (c.status === 'done' && c.value) { text = c.value; ready = true; }
    else text = 'Hesaplanamadı.';
    setText(el.checksumValue, text);
    el.checksumValue.classList.toggle('pending', !ready);
    setHidden(el.checksumCopy, !ready);
  }

  function renderScan(r) {
    const s = r.scan;
    setHidden(el.scan, !s);
    if (!s) return;
    el.scan.dataset.state = s.status || '';
    const text = {
      running: 'Taranıyor…',
      clean: 'Temiz — tehdit bulunmadı',
      infected: `Tehdit bulundu${s.detail ? `: ${s.detail}` : ''}`,
      error: `Taranamadı${s.detail ? `: ${s.detail}` : ''}`,
    }[s.status] || s.detail || '—';
    setText(el.scanText, text);
  }

  function startCountdown() {
    if (countdownUsed) return;
    countdownUsed = true;
    const until = Date.now() + AUTO_CLOSE_MS;
    setHidden(el.countdown, false);
    const step = () => {
      const left = Math.max(0, until - Date.now());
      setText(el.countdownText, `Pencere ${Math.ceil(left / 1000)} sn içinde kapanacak`);
      el.countdownRing.style.setProperty('--p', `${(left / AUTO_CLOSE_MS) * 100}%`);
      if (left <= 0) { stopCountdown(); closeWindow(); return; }
      countdown = setTimeout(step, 100);
    };
    step();
  }

  function stopCountdown() {
    clearTimeout(countdown);
    countdown = null;
    setHidden(el.countdown, true);
  }

  function toggleMenu(open) {
    setHidden(el.checksumMenu, !open);
    el.checksumBtn.setAttribute('aria-expanded', String(open));
    if (open) el.checksumMenu.querySelector('button').focus();
  }

  async function act(path, body, okText) {
    try {
      await post(`/api/downloads/${enc(id)}/${path}`, body);
      if (okText) toast(okText);
    } catch (error) {
      toast(error.message || 'İşlem tamamlanamadı.');
    }
  }

  el.open.addEventListener('click', () => { stopCountdown(); act('open'); });
  el.reveal.addEventListener('click', () => { stopCountdown(); act('reveal'); });
  el.close.addEventListener('click', closeWindow);
  byId('d-countdown-stop').addEventListener('click', stopCountdown);
  el.checksumBtn.addEventListener('click', event => {
    event.stopPropagation();
    stopCountdown();
    toggleMenu(el.checksumMenu.hidden);
  });
  el.checksumMenu.addEventListener('click', async event => {
    const algo = event.target.closest('[data-algo]')?.dataset.algo;
    if (!algo) return;
    toggleMenu(false);
    requestedAlgo = algo;
    if (record) renderChecksum({ ...record, checksum: null });
    await act('checksum', { algo });
  });
  el.checksumMenu.addEventListener('keydown', event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const items = [...el.checksumMenu.querySelectorAll('button')];
    const i = items.indexOf(document.activeElement);
    const next = event.key === 'ArrowDown' ? (i + 1) % items.length : (i - 1 + items.length) % items.length;
    items[next].focus();
  });
  document.addEventListener('click', event => {
    if (!el.checksumMenu.hidden && !event.target.closest('.menu-wrap')) toggleMenu(false);
  });
  el.checksumCopy.addEventListener('click', async () => {
    const value = record?.checksum?.value;
    if (value && await copyText(value)) {
      flashCopied(el.checksumCopy);
      toast('Sağlama değeri kopyalandı');
    }
  });
  el.autoclose.addEventListener('change', async () => {
    const value = el.autoclose.checked;
    if (!value) stopCountdown();
    try {
      await updateSettings({ ui: { close_window_on_complete: value } });
      toast(value ? 'Pencereler indirme bitince kendiliğinden kapanacak' : 'Otomatik kapatma kapalı');
    } catch (error) {
      el.autoclose.checked = !value;
      toast(error.message || 'Ayar kaydedilemedi.');
    }
  });

  return view;
}
