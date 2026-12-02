// Transkriptler view: library (search, rename, delete) + detail (progress/transfer panel,
// cancel/retry, audio player synced with segments, search, uncertain filter, edit/save,
// copy, export, source download).

import { del, enc, get, patch, post } from '../api.js';
import { byId, copyText, h, icon, prefersReducedMotion, setHidden, setIcon, setText } from '../dom.js';
import { confirmDialog, promptDialog } from '../components/dialogs.js';
import { menuButton } from '../components/menu.js';
import { toast, toastError } from '../components/toast.js';
import { formatBytes, formatClock, formatDate, formatEta, formatPercent, formatSpeed } from '../format.js';
import { MODELS } from '../logic/settings.js';
import { markOffline, setBadge } from '../sidebar.js';
import { state } from '../state.js';

export const JOB_STATUS = {
  queued: 'Sırada', downloading: 'Kaynak alınıyor', preparing: 'Ses hazırlanıyor',
  loading_model: 'Model hazırlanıyor', transcribing: 'Yazıya dönüştürülüyor', completed: 'Tamamlandı',
  failed: 'Başarısız', cancelled: 'İptal edildi', waiting_network: 'Bağlantı bekleniyor', interrupted: 'Kesildi',
};
export const JOB_ACTIVE = new Set(['queued', 'downloading', 'preparing', 'loading_model', 'transcribing', 'waiting_network']);
const JOB_FAILED = new Set(['failed', 'cancelled', 'interrupted']);

const local = {
  visible: false,
  current: null,
  editing: false,
  dirty: false,
  retrying: false,
  request: 0,
  fingerprint: '',
  serverDisconnected: false,
};
const libraryRows = new Map();
let navigateTo = () => {};
let listTimer = null;
let detailTimer = null;

const el = id => byId(id);
const titleOf = job => job?.title || 'Adsız kayıt';
const modelLabel = id => MODELS.find(m => m.id === id)?.label;

// ───────────────────────── library ─────────────────────────

function libraryEntries(job) {
  const active = JOB_ACTIVE.has(job.status);
  return [
    { label: 'Adını düzenle', icon: 'edit', onSelect: () => renameJob(job) },
    'separator',
    { label: active ? 'Sil (önce iptal et)' : 'Sil…', icon: 'trash', danger: true, disabled: active, onSelect: () => deleteJob(job) },
  ];
}

function createLibraryRow(job) {
  const row = { job, signature: '' };
  row.glyph = h('span', { class: 'lib-icon' }, icon('transcript'));
  row.title = h('span', { class: 'lib-title' });
  row.meta = h('span', { class: 'lib-meta' });
  row.open = h('button', { type: 'button', class: 'lib-open' }, row.glyph, h('span', { class: 'lib-text' }, row.title, row.meta));
  row.open.addEventListener('click', () => navigateTo({ view: 'transcripts', job: row.job.id }));
  row.more = menuButton('Kayıt işlemleri', () => libraryEntries(row.job));
  row.el = h('div', { class: 'lib-row', role: 'listitem' }, row.open, row.more);
  return row;
}

function updateLibraryRow(row, job) {
  row.job = job;
  const selected = local.current?.id === job.id;
  const signature = JSON.stringify([job.title, job.status, job.created_at, job.options?.action, selected]);
  if (signature === row.signature) return;
  row.signature = signature;
  const active = JOB_ACTIVE.has(job.status);
  row.el.classList.toggle('active', selected);
  if (selected) row.open.setAttribute('aria-current', 'true');
  else row.open.removeAttribute('aria-current');
  row.el.dataset.status = job.status;
  setIcon(row.glyph.querySelector('svg'), active ? 'loader' : JOB_FAILED.has(job.status) ? 'alert' : job.options?.action === 'download' ? 'download' : 'transcript');
  row.glyph.classList.toggle('spin', active);
  setText(row.title, titleOf(job));
  setText(row.meta, [formatDate(job.created_at), JOB_STATUS[job.status] || job.status].filter(Boolean).join(' · '));
  row.more.setAttribute('aria-label', `${titleOf(job)} işlemleri`);
}

function renderLibrary() {
  const list = el('library-list');
  const query = el('library-search').value.trim().toLocaleLowerCase('tr');
  const jobs = state.jobs.filter(job => titleOf(job).toLocaleLowerCase('tr').includes(query));
  setText(el('job-count'), String(state.jobs.length));
  const keep = new Set(jobs.map(job => job.id));
  for (const [id, row] of libraryRows) if (!keep.has(id)) { row.el.remove(); libraryRows.delete(id); }
  let previous = null;
  for (const job of jobs) {
    let row = libraryRows.get(job.id);
    if (!row) { row = createLibraryRow(job); libraryRows.set(job.id, row); }
    updateLibraryRow(row, job);
    const expected = previous ? previous.nextSibling : list.firstChild;
    if (row.el !== expected) list.insertBefore(row.el, expected);
    previous = row.el;
  }
  let empty = list.querySelector('.lib-empty');
  if (!jobs.length) {
    if (!empty) {
      empty = h('p', { class: 'lib-empty' });
      list.append(empty);
    }
    setText(empty, query ? 'Bu isimde bir kayıt yok.' : 'İlk transkriptin burada yerini alacak.');
  } else {
    empty?.remove();
  }
  setBadge('transcripts', state.jobs.filter(job => JOB_ACTIVE.has(job.status)).length);
}

async function refreshJobs() {
  try {
    const data = await get('/api/jobs');
    state.jobs = Array.isArray(data) ? data : (data?.jobs || []);
    local.serverDisconnected = false;
    markOffline(false);
    renderLibrary();
  } catch (error) {
    local.serverDisconnected = error.status === 0;
    if (error.status === 0) markOffline(true);
  }
}

async function renameJob(target) {
  const title = await promptDialog({ title: 'Adını düzenle', label: 'Kaydın adı', value: titleOf(target), maxLength: 200 });
  if (title === null) return;
  if (!title) { toast('Ad boş bırakılamaz.', { type: 'error' }); return; }
  try {
    const job = await patch(`/api/jobs/${enc(target.id)}`, { title: title.slice(0, 200) });
    if (local.current?.id === target.id && job) { local.current = job; renderDetail(job); }
    await refreshJobs();
    toast('Ad güncellendi.', { type: 'success' });
  } catch (error) { toastError(error); }
}

async function deleteJob(target) {
  if (JOB_ACTIVE.has(target.status)) { toast('Silmek için önce işlemi iptal et.', { type: 'error' }); return; }
  const { ok } = await confirmDialog({
    title: 'Transkript silinsin mi?',
    message: `“${titleOf(target)}” ve bu kayda ait dosyalar kalıcı olarak silinecek.`,
    confirmLabel: 'Sil', danger: true,
  });
  if (!ok) return;
  try {
    await del(`/api/jobs/${enc(target.id)}`);
    if (local.current?.id === target.id) {
      local.dirty = false;
      navigateTo({ view: 'transcripts', job: null }, { replace: true });
    }
    await refreshJobs();
    toast('Transkript silindi.');
  } catch (error) { toastError(error); }
}

// ───────────────────────── detail ─────────────────────────

function clearEdit() {
  local.editing = false;
  local.dirty = false;
  setHidden(el('save-button'), true);
  setHidden(el('discard-button'), true);
  setHidden(el('edit-button'), false);
  el('transcript-search').disabled = false;
  el('uncertain-only').disabled = false;
  local.fingerprint = '';
}

/** Ask before dropping unsaved edits. Resolves true when it is OK to leave. */
export async function confirmLeave() {
  if (!local.dirty) return true;
  const { ok } = await confirmDialog({
    title: 'Kaydedilmemiş değişiklikler',
    message: 'Kaydetmediğin metin değişiklikleri silinecek. Devam edilsin mi?',
    confirmLabel: 'Değişiklikleri at', danger: true,
  });
  if (ok) clearEdit();
  return ok;
}

export function hasUnsavedChanges() {
  return local.dirty;
}

function showEmptyDetail() {
  local.request += 1;
  local.current = null;
  clearEdit();
  el('audio-player').pause();
  setHidden(el('detail'), true);
  setHidden(el('detail-empty'), false);
  renderLibrary();
}

async function openJob(id) {
  if (local.current?.id === id && !el('detail').hidden) return;
  const request = ++local.request;
  try {
    const job = await get(`/api/jobs/${enc(id)}`);
    if (request !== local.request) return;
    local.current = job;
    clearEdit();
    el('transcript-search').value = '';
    el('uncertain-only').checked = false;
    setHidden(el('detail-empty'), true);
    setHidden(el('detail'), false);
    renderDetail(job);
    renderLibrary();
    el('detail').scrollTop = 0;
    scheduleDetail();
  } catch (error) {
    if (request !== local.request) return;
    toastError(error);
    if (error.status === 404) navigateTo({ view: 'transcripts', job: null }, { replace: true });
  }
}

function renderTransfer(job) {
  const transfer = job.download;
  const visible = Boolean(transfer && typeof transfer === 'object' && JOB_ACTIVE.has(job.status));
  setHidden(el('transfer-panel'), !visible);
  setHidden(el('local-connection-alert'), !local.serverDisconnected);
  if (!visible) return;
  const model = transfer.phase === 'model';
  const phase = model ? 'Model indirmesi' : 'Kaynak indirmesi';
  const waiting = transfer.state === 'waiting_network' || job.status === 'waiting_network';
  const retrying = transfer.state === 'retrying';
  const complete = transfer.state === 'complete' || transfer.stage === 'ready';
  const metadata = transfer.stage === 'metadata' && !complete;
  const verifying = transfer.stage === 'verifying' && !complete;
  const actual = !metadata && !verifying && !complete;
  const attempt = Number(transfer.attempt) || 0;
  const title = verifying ? 'Doğrulanıyor' : metadata ? 'Hazırlanıyor' : complete ? 'Tamamlandı'
    : waiting ? 'Bağlantı bekleniyor' : retrying ? 'Yeniden deneniyor' : 'İndiriliyor';
  el('transfer-panel').classList.toggle('waiting', (waiting || retrying) && !verifying);
  setText(el('transfer-phase'), model ? 'MODEL DOSYALARI · TEK SEFERLİK' : 'VİDEO / SES KAYNAĞI');
  setText(el('transfer-name'), model ? `Konuşma modeli · ${modelLabel(job.options?.model) || job.options?.model || 'Whisper'}` : titleOf(job));
  setText(el('transfer-description'), verifying ? 'Dosya bütünlüğü kontrolü' : metadata ? 'İndirme hazırlığı' : phase);
  setText(el('transfer-state'), title);

  const numeric = transfer.percent !== null && transfer.percent !== undefined && Number.isFinite(Number(transfer.percent));
  const percent = numeric ? Math.min(100, Math.max(0, Number(transfer.percent))) : null;
  const bar = el('transfer-progress');
  if (!actual && !complete) {
    bar.removeAttribute('value');
    bar.setAttribute('aria-valuetext', title);
    setText(el('transfer-percent'), verifying ? 'Doğrulanıyor' : 'Hazırlanıyor');
  } else if (percent === null) {
    bar.removeAttribute('value');
    bar.setAttribute('aria-valuetext', 'Toplam boyut bilinmiyor');
    setText(el('transfer-percent'), 'Boyut bilinmiyor');
  } else {
    bar.value = percent;
    bar.setAttribute('aria-valuetext', `${phase} yüzde ${Math.floor(percent)}`);
    setText(el('transfer-percent'), formatPercent(percent));
  }
  const estimate = transfer.total_is_estimate && transfer.total_bytes !== null && transfer.total_bytes !== undefined ? '≈ ' : '';
  setText(el('transfer-bytes'), actual || complete
    ? `${formatBytes(transfer.downloaded_bytes ?? 0)} / ${estimate}${formatBytes(transfer.total_bytes, '?')}` : '—');
  const speed = transfer.speed_bps;
  setText(el('transfer-speed'), !actual ? '—' : waiting ? 'Bekleniyor'
    : speed === null || speed === undefined || !Number.isFinite(Number(speed)) ? 'Ölçülüyor' : formatSpeed(speed));
  setText(el('transfer-eta'), complete ? 'Tamamlandı' : !actual || waiting || retrying ? 'Hesaplanıyor' : formatEta(transfer.eta_seconds, 'Hesaplanıyor'));

  let note;
  if (verifying) note = `Dosyaların bütünlüğü bilgisayarında kontrol ediliyor.${model ? ' Bu, bir kez indirilen konuşma modelidir; video dosyan değildir.' : ''}`;
  else if (metadata) note = waiting ? 'İndirme bilgileri için bağlantı bekleniyor; bağlantı gelince otomatik yeniden denenecek.'
    : retrying ? `İndirme bilgileri yeniden alınıyor${attempt > 0 ? ` · Deneme ${attempt}` : ''}.`
      : 'Dosya listesi ve boyutlar hazırlanıyor. Aktarım başlayınca hız ve boyut burada görünür.';
  else if (waiting) note = 'İndirme bağlantısı bekleniyor. Bağlantı gelince otomatik olarak yeniden denenecek.';
  else if (retrying) note = `İndirme yeniden deneniyor${attempt > 0 ? ` · Deneme ${attempt}` : ''}. Tamamlanan parçalar korunur.`;
  else if (complete) note = 'İndirme tamamlandı. Sonraki aşama hazırlanıyor.';
  else note = `Veri aktarımı sürüyor${attempt > 1 ? ` · Deneme ${attempt}` : ''}.${model ? ' Bu boyut konuşma modeline aittir, videona değil; model yalnızca bir kez indirilir.' : ''}`;
  setText(el('transfer-network'), note);

  const heartbeat = Date.parse(job.updated_at || transfer.last_activity_at || '');
  const elapsed = Number.isFinite(heartbeat) ? Math.max(0, Date.now() - heartbeat) : 0;
  const stale = !complete && elapsed > 45000;
  setHidden(el('transfer-heartbeat'), !stale);
  setText(el('transfer-heartbeat'), stale ? `Son güncelleme ${formatEta(elapsed / 1000)} önce alındı. Yeni durum bekleniyor; işlemi iptal edebilirsin.` : '');
}

function renderDetail(job) {
  setText(el('detail-title'), titleOf(job));
  const download = job.options?.action === 'download';
  setText(el('detail-meta'), [
    formatDate(job.created_at),
    download ? 'Kaynak indirme' : job.options?.model ? `Model: ${modelLabel(job.options.model) || job.options.model}` : '',
    job.duration ? `${formatClock(job.duration)} kayıt` : '',
    job.language ? String(job.language).toUpperCase() : '',
  ].filter(Boolean).join('  ·  '));

  const active = JOB_ACTIVE.has(job.status);
  const failed = JOB_FAILED.has(job.status);
  setHidden(el('progress-card'), !active);
  setText(el('job-status'), JOB_STATUS[job.status] || job.status);
  el('job-status').dataset.tone = job.status === 'waiting_network' ? 'warning' : 'accent';
  const progress = Math.min(100, Math.max(0, Number(job.progress) || 0));
  el('job-progress').value = progress;
  setText(el('progress-value'), formatPercent(Math.floor(progress)));
  setText(el('job-message'), local.serverDisconnected && active ? 'Yerel uygulama bağlantısı kesildi. Yeni durum alınamıyor.' : job.message || 'İşlem sürüyor…');
  el('cancel-button').disabled = false;
  renderTransfer(job);

  setHidden(el('job-error-card'), !failed);
  el('retry-button').disabled = local.retrying;
  setText(el('job-error'), job.error || (job.status === 'cancelled'
    ? 'İşlem iptal edildi. Hazır olan bölümler varsa aşağıda saklandı.'
    : job.status === 'interrupted' ? 'Uygulama kapandığı için işlem kesildi. Önbellekteki dosyalarla yeniden deneyebilirsin.'
      : 'İşlem tamamlanamadı.'));

  const segments = job.segments || [];
  const hasSegments = segments.length > 0;
  const sourceReady = job.media_download_available === true;
  setHidden(el('download-card'), !sourceReady);
  el('source-download').href = `/api/jobs/${enc(job.id)}/download`;
  setText(el('download-message'), [
    job.saved_to_downloads ? `${job.saved_filename || 'Dosya'} İndirilenler klasörüne kaydedildi.` : job.message || 'Dosyan hazır.',
    job.source_note || '',
  ].filter(Boolean).join(' '));
  setText(el('source-download').querySelector('span'), job.saved_to_downloads ? 'Bir kopya daha kaydet' : 'Kaynak dosyayı indir');

  setHidden(el('transcript-card'), download);
  const playable = hasSegments || (job.status === 'completed' && !download);
  setHidden(el('player-card'), !playable);
  const player = el('audio-player');
  const media = `/api/jobs/${enc(job.id)}/media`;
  if (playable && player.getAttribute('src') !== media) {
    player.src = media;
    player.playbackRate = Number(el('playback-speed').value);
  } else if (!playable && player.getAttribute('src')) {
    player.pause();
    player.removeAttribute('src');
    player.load();
  }
  if (!local.editing) {
    el('edit-button').disabled = !hasSegments || active;
    el('copy-button').disabled = !hasSegments;
    el('export-button').disabled = !hasSegments || active;
    renderSegments();
  }
  el('delete-button').disabled = active;
  el('delete-button').title = active ? 'Silmek için önce işlemi iptal et' : 'Transkripti sil';
}

function appendHighlighted(node, text, query) {
  if (!query) { node.textContent = text; return; }
  const haystack = text.toLocaleLowerCase('tr');
  const needle = query.toLocaleLowerCase('tr');
  let position = 0;
  let index;
  while ((index = haystack.indexOf(needle, position)) !== -1) {
    node.append(document.createTextNode(text.slice(position, index)), h('mark', { text: text.slice(index, index + query.length) }));
    position = index + query.length;
  }
  node.append(document.createTextNode(text.slice(position)));
}

function onPastePlain(event) {
  event.preventDefault();
  const plain = event.clipboardData.getData('text/plain');
  const selection = window.getSelection();
  if (!selection.rangeCount) return;
  const range = selection.getRangeAt(0);
  range.deleteContents();
  const node = document.createTextNode(plain);
  range.insertNode(node);
  range.setStartAfter(node);
  range.collapse(true);
  selection.removeAllRanges();
  selection.addRange(range);
  local.dirty = true;
}

function renderSegments(force = false) {
  const job = local.current;
  if (!job) return;
  const all = job.segments || [];
  const query = el('transcript-search').value.trim();
  const only = el('uncertain-only').checked;
  const needle = query.toLocaleLowerCase('tr');
  const segments = all.filter(segment => (!only || segment.uncertain) && (!query || String(segment.text).toLocaleLowerCase('tr').includes(needle)));
  const fingerprint = JSON.stringify([job.id, segments, query, only, local.editing]);
  if (!force && fingerprint === local.fingerprint) return;
  local.fingerprint = fingerprint;
  setText(el('segment-count'), `${all.length} bölüm${query || only ? ` · ${segments.length} eşleşme` : ''}`);
  const container = el('transcript-segments');
  if (!segments.length) {
    const active = JOB_ACTIVE.has(job.status);
    container.replaceChildren(h('div', { class: 'empty empty-sm' },
      h('div', { class: 'empty-art' }, icon(all.length ? 'search' : 'wave')),
      h('h3', { text: all.length ? 'Aradığın bölüm bulunamadı' : active ? 'Kelimeler birazdan burada' : 'Henüz metin yok' }),
      h('p', { text: all.length ? 'Arama sözcüğünü veya filtreyi değiştirebilirsin.'
        : active ? 'İşlenen bölümler hazır oldukça burada görünür.'
          : job.status === 'completed' ? 'Bu kayıtta tanınabilir konuşma bulunamadı.' : 'İşlem tamamlandığında transkript burada görünür.' })));
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const segment of segments) {
    const stamp = formatClock(segment.start);
    const time = h('button', { type: 'button', class: 'seg-time', title: 'Bu anı dinle', 'aria-label': `${stamp} anını dinle`, text: stamp });
    time.addEventListener('click', () => seekTo(segment.start));
    const text = h('p', { class: 'seg-text' });
    if (local.editing) {
      text.contentEditable = 'true';
      text.setAttribute('role', 'textbox');
      text.setAttribute('aria-label', `${stamp} bölümü`);
      text.spellcheck = true;
      text.textContent = segment.text;
      text.addEventListener('input', () => { local.dirty = true; });
      text.addEventListener('paste', onPastePlain);
    } else {
      appendHighlighted(text, String(segment.text), query);
    }
    const row = h('div', { class: 'seg', dataset: { segmentId: String(segment.id), start: String(segment.start), end: String(segment.end) } }, time, text);
    if (segment.uncertain) {
      row.classList.add('uncertain');
      row.append(h('span', {
        class: 'seg-flag', title: 'Bu bölümde tanıma belirsizliği var. Kaydı dinleyerek kontrol et.', 'aria-label': 'Kontrol öneriliyor', role: 'img',
      }, icon('flag')));
    }
    fragment.append(row);
  }
  container.replaceChildren(fragment);
  highlightCurrent();
}

let lastCurrent = null;
function highlightCurrent() {
  const player = el('audio-player');
  const t = player.currentTime;
  let current = null;
  for (const row of el('transcript-segments').children) {
    if (!row.classList.contains('seg')) continue;
    const on = t >= Number(row.dataset.start) && t < Number(row.dataset.end);
    row.classList.toggle('current', on);
    if (on) current = row;
  }
  if (current && current !== lastCurrent && !player.paused && !local.editing) {
    const box = el('detail').getBoundingClientRect();
    const rect = current.getBoundingClientRect();
    if (rect.top < box.top || rect.bottom > box.bottom) {
      current.scrollIntoView({ block: 'center', behavior: prefersReducedMotion() ? 'auto' : 'smooth' });
    }
  }
  lastCurrent = current;
}

function seekTo(seconds) {
  const player = el('audio-player');
  player.currentTime = Number(seconds) || 0;
  player.play().catch(() => toast('Dinlemek için oynat düğmesine bas.'));
  highlightCurrent();
}

// ───────────────────────── polling ─────────────────────────

function scheduleList() {
  clearTimeout(listTimer);
  const anyActive = state.jobs.some(job => JOB_ACTIVE.has(job.status));
  const delay = local.visible && anyActive ? 1500 : 5000;
  listTimer = setTimeout(async () => {
    await refreshJobs();
    scheduleList();
  }, delay * (document.hidden ? 3 : 1));
}

function scheduleDetail() {
  clearTimeout(detailTimer);
  if (!local.visible || !local.current) return;
  const delay = JOB_ACTIVE.has(local.current.status) ? 1500 : 6000;
  detailTimer = setTimeout(async () => {
    const current = local.current;
    if (!current || !local.visible) return;
    const request = local.request;
    try {
      const fresh = await get(`/api/jobs/${enc(current.id)}`);
      local.serverDisconnected = false;
      if (request === local.request && local.current?.id === current.id) {
        local.current = fresh;
        renderDetail(fresh);
      }
    } catch (error) {
      local.serverDisconnected = error.status === 0;
      if (local.current && JOB_ACTIVE.has(local.current.status)) renderDetail(local.current);
    }
    scheduleDetail();
  }, delay);
}

// ───────────────────────── wiring ─────────────────────────

export function initTranscriptsView({ navigate }) {
  navigateTo = navigate;
  el('library-search').addEventListener('input', renderLibrary);
  el('transcript-search').addEventListener('input', () => renderSegments());
  el('uncertain-only').addEventListener('change', () => renderSegments());
  el('audio-player').addEventListener('timeupdate', highlightCurrent);
  el('audio-player').addEventListener('error', () => {
    if (local.current?.status === 'completed' && el('audio-player').getAttribute('src')) {
      toast('Ses kaydı açılamadı. Kaynak dosya kaldırılmış olabilir.', { type: 'error' });
    }
  });
  el('playback-speed').addEventListener('change', () => { el('audio-player').playbackRate = Number(el('playback-speed').value); });

  el('rename-button').addEventListener('click', () => { if (local.current) renameJob(local.current); });
  el('delete-button').addEventListener('click', () => { if (local.current) deleteJob(local.current); });

  el('retry-button').addEventListener('click', async () => {
    if (!local.current || local.retrying || !(await confirmLeave())) return;
    const id = local.current.id;
    local.retrying = true;
    el('retry-button').disabled = true;
    try {
      const job = await post(`/api/jobs/${enc(id)}/retry`);
      if (local.current?.id === id && job) { local.current = job; clearEdit(); renderDetail(job); }
      await refreshJobs();
      scheduleDetail();
      toast('İşlem önbellekteki dosyalarla yeniden başlatıldı.', { type: 'success' });
    } catch (error) { toastError(error); }
    finally { local.retrying = false; el('retry-button').disabled = false; }
  });

  el('cancel-button').addEventListener('click', async () => {
    if (!local.current) return;
    const id = local.current.id;
    el('cancel-button').disabled = true;
    try {
      const job = await post(`/api/jobs/${enc(id)}/cancel`);
      if (local.current?.id === id && job) { local.current = job; renderDetail(job); }
      await refreshJobs();
    } catch (error) {
      toastError(error);
      el('cancel-button').disabled = false;
    }
  });

  el('edit-button').addEventListener('click', () => {
    local.editing = true;
    local.dirty = false;
    el('transcript-search').value = '';
    el('uncertain-only').checked = false;
    el('transcript-search').disabled = true;
    el('uncertain-only').disabled = true;
    setHidden(el('edit-button'), true);
    setHidden(el('save-button'), false);
    setHidden(el('discard-button'), false);
    el('copy-button').disabled = true;
    el('export-button').disabled = true;
    renderSegments(true);
    el('transcript-segments').querySelector('.seg-text')?.focus();
  });

  el('discard-button').addEventListener('click', async () => {
    if (!(await confirmLeave())) return;
    clearEdit();
    renderDetail(local.current);
  });

  el('save-button').addEventListener('click', async () => {
    if (!local.current) return;
    const segments = (local.current.segments || []).map(segment => ({ ...segment }));
    const byKey = new Map(segments.map(segment => [String(segment.id), segment]));
    for (const row of el('transcript-segments').querySelectorAll('.seg')) {
      const segment = byKey.get(row.dataset.segmentId);
      if (segment) segment.text = row.querySelector('.seg-text').textContent.trim();
    }
    el('save-button').disabled = true;
    try {
      const job = await patch(`/api/jobs/${enc(local.current.id)}`, { segments });
      local.current = job;
      clearEdit();
      renderDetail(job);
      toast('Metin kaydedildi.', { type: 'success' });
    } catch (error) { toastError(error); }
    finally { el('save-button').disabled = false; }
  });

  el('copy-button').addEventListener('click', async () => {
    if (!local.current) return;
    const text = (local.current.segments || []).map(segment => segment.text).join('\n');
    if (await copyText(text)) toast('Transkript panoya kopyalandı.', { type: 'success' });
    else toast('Panoya erişilemedi. TXT olarak dışa aktarabilirsin.', { type: 'error' });
  });

  el('export-button').addEventListener('click', () => {
    if (!local.current) return;
    const format = el('export-format').value;
    const link = h('a', { href: `/api/jobs/${enc(local.current.id)}/export?format=${enc(format)}`, download: `${titleOf(local.current)}.${format}`, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
  });

  window.addEventListener('beforeunload', event => {
    if (local.dirty) { event.preventDefault(); event.returnValue = ''; }
  });

  refreshJobs().then(scheduleList);
}

export async function showTranscriptsView({ job }) {
  local.visible = true;
  if (job) await openJob(job);
  else showEmptyDetail();
  renderLibrary();
  scheduleList();
  scheduleDetail();
}

export function hideTranscriptsView() {
  local.visible = false;
  clearTimeout(detailTimer);
  el('audio-player').pause();
}

/** Called after a new job is created elsewhere (Yeni view). */
export async function jobCreated(job) {
  if (job && job.id) {
    state.jobs = [job, ...state.jobs.filter(item => item.id !== job.id)];
    renderLibrary();
  }
  await refreshJobs();
}

