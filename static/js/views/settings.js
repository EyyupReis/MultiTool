// Ayarlar view: download, capture, transcription defaults, appearance and the extension card.
// Every control saves itself through the debounced PUT /api/settings queue.

import { get, post } from '../api.js';
import { byId, copyText, fillSelect, h, setHidden, setIcon, setText } from '../dom.js';
import { openSchedulerDialog } from '../components/scheduler-dialog.js';
import { pickFolder } from '../components/folder-picker.js';
import { segmented } from '../components/segmented.js';
import { toast, toastError } from '../components/toast.js';
import {
  ext, loadExtensionInfo, refreshExtensionStatus, runInstallFlow,
} from '../extension.js';
import {
  allLoaded, browserState, installLabel, installedBrowsers, manualSteps, splitStep, subjectName,
} from '../logic/extension.js';
import { afterDoneLabel, schedulerSummary } from '../logic/scheduler.js';
import {
  FILENAME_STYLES, LANGUAGES, MODELS, PROFILES, SPONSORBLOCK, VIDEO_FORMATS, YOUTUBE_BROWSERS, VIDEO_HEIGHTS, clampInt, parseExtensions, transcribePayload,
} from '../logic/settings.js';
import { on, state, updateSettings } from '../state.js';
import { currentTheme, setTheme } from '../theme.js';

const el = id => byId(id);
let kindControl = null;
let themeControl = null;

function save(patch) {
  updateSettings(patch, { silent: true });
  setText(el('settings-save-state'), 'Kaydediliyor…');
}

async function renderPace() {
  try {
    const { pace } = await get('/api/youtube');
    setText(el('set-yt-pace-note'), `Şu an saatte en fazla ${pace.per_hour} video (YouTube sınırı ${pace.session ? 'oturumla' : 'oturumsuz'} yaklaşık ${pace.known_limit}). `
      + `Son bir saatte ${pace.used} video okundu.${pace.learned_limit ? ` Bu bağlantıda doğrulama ${pace.learned_limit} videodan sonra çıkmıştı; tempo ona göre düşürüldü.` : ''}`);
  } catch { /* older server */ }
}

const FINE_SWITCHES = [['set-yt-pace', 'youtube_auto_pace'], ['set-skip-have', 'skip_downloaded'], ['set-list-folder', 'list_subfolder'],
  ['set-list-number', 'list_numbered'], ['set-embed-meta', 'embed_metadata'], ['set-embed-cover', 'embed_cover']];

function renderModelNote() {
  const model = MODELS.find(m => m.id === el('set-model').value);
  setText(el('set-model-note'), model ? `${model.note} Tek seferlik indirme: ${model.size}.` : '');
}

function syncFromSettings() {
  const { download: d, capture: c, transcribe: t, ui } = state.settings;
  const focused = document.activeElement;
  const setValue = (id, value) => { if (focused !== el(id)) el(id).value = String(value ?? ''); };
  setValue('set-connections', d.connections);
  setText(el('set-connections-out'), String(d.connections));
  setValue('set-concurrent', d.max_concurrent);
  setText(el('set-concurrent-out'), String(d.max_concurrent));
  setValue('set-speed', d.speed_limit_kbps);
  el('set-sort').checked = Boolean(d.sort_into_folders);
  setValue('set-folder', d.folder || '');
  kindControl.set(d.media_kind === 'audio' ? 'audio' : 'video');
  setValue('set-video-format', d.video_format);
  setValue('set-video-height', VIDEO_HEIGHTS.some(v => v.id === Number(d.video_height)) ? Number(d.video_height) : 0);
  el('set-progress-window').checked = ui.show_progress_window !== false;
  el('set-close-window').checked = Boolean(ui.close_window_on_complete);
  el('set-notify').checked = d.notify_on_complete !== false;
  el('set-clipboard').checked = d.monitor_clipboard !== false;
  el('set-clamav').checked = Boolean(d.scan_with_clamav);
  el('set-ask-folder').checked = d.ask_folder !== false;
  el('set-save-transcript').checked = Boolean(d.save_transcript);
  el('set-save-audio').checked = Boolean(d.save_audio_too);
  el('set-whisper').checked = d.whisper_fallback !== false;
  setValue('set-yt-browser', d.youtube_browser);
  renderPace();
  setValue('set-yt-delay', d.youtube_delay);
  setText(el('set-yt-delay-out'), `${d.youtube_delay} sn`);
  setValue('set-name-style', d.filename_style);
  setValue('set-sponsor', d.sponsorblock);
  for (const [id, key] of FINE_SWITCHES) el(id).checked = Boolean(d[key]);
  renderHealthNotes();
  renderSchedulerCard();
  el('set-capture').checked = Boolean(c.enabled);
  setValue('set-min-size', c.min_size_mb);
  setValue('set-skip', (c.skip_extensions || []).join(', '));
  setValue('set-model', t.model);
  setValue('set-language', t.language);
  setValue('set-profile', t.transcription_profile);
  setValue('set-hotwords', t.hotwords);
  themeControl.set(currentTheme());
  renderModelNote();
}

/** ClamAV / clipboard availability comes from GET /api/health. */
function renderHealthNotes() {
  const health = state.health || {};
  const clamav = el('set-clamav');
  const missing = health.clamav === false;
  clamav.disabled = missing;
  clamav.closest('.setting').classList.toggle('is-disabled', missing);
  setText(el('set-clamav-note'), missing
    ? 'ClamAV (clamscan) bu bilgisayarda kurulu değil. Kurulunca bu seçenek etkinleşir.'
    : 'Tamamlanan her dosya clamscan ile taranır; sonuç listede rozet olarak görünür.');
  setText(el('set-clipboard-note'), health.clipboard === false
    ? 'Kopyaladığın indirilebilir bağlantılar için ekleme penceresi açılır. Pano aracı bulunamadı (wl-paste / xclip / xsel); kurulunca çalışır.'
    : 'Kopyaladığın indirilebilir bağlantılar için ekleme penceresi açılır.');
}

function renderSchedulerCard() {
  const scheduler = state.settings.scheduler || {};
  setText(el('set-sched-summary'), `Zamanlayıcı: ${schedulerSummary(scheduler)}`);
  setText(el('set-sched-detail'), `Bitince: ${afterDoneLabel(scheduler.after_done)}`);
}

function transcribeValues() {
  return {
    model: el('set-model').value,
    language: el('set-language').value,
    transcription_profile: el('set-profile').value,
    hotwords: el('set-hotwords').value,
  };
}

// ───────────── Tarayıcı uzantısı kartı ─────────────

function extensionFolder() {
  return ext.status?.folder || ext.folder || ext.info?.folder || '';
}

function renderBrowserRows() {
  const host = el('ext-browsers');
  const browsers = installedBrowsers(ext.status);
  let rows;
  if (!ext.status && !ext.statusError) {
    rows = [h('li', { class: 'ext-browser', dataset: { tone: 'muted' } },
      h('span', { class: 'ext-dot', 'aria-hidden': 'true' }), h('span', { class: 'ext-browser-name', text: 'Tarayıcılar denetleniyor…' }))];
  } else if (!ext.status) {
    rows = [h('li', { class: 'ext-browser', dataset: { tone: 'warning' } },
      h('span', { class: 'ext-dot', 'aria-hidden': 'true' }),
      h('span', { class: 'ext-browser-name', text: 'Tarayıcı durumu alınamadı' }),
      h('span', { class: 'ext-browser-state', text: 'Yine de eklemeyi deneyebilir ya da aşağıdan elle kurabilirsin.' }))];
  } else if (!browsers.length) {
    rows = [h('li', { class: 'ext-browser', dataset: { tone: 'warning' } },
      h('span', { class: 'ext-dot', 'aria-hidden': 'true' }),
      h('span', { class: 'ext-browser-name', text: 'Desteklenen tarayıcı bulunamadı' }),
      h('span', { class: 'ext-browser-state', text: 'Brave, Chrome, Chromium ya da Edge kurulu olmalı.' }))];
  } else {
    rows = browsers.map(browser => {
      const view = browserState(browser, { restarted: ext.restarted.has(browser.id) });
      return h('li', { class: 'ext-browser', dataset: { tone: view.tone, state: view.key } },
        h('span', { class: 'ext-dot', 'aria-hidden': 'true' }),
        h('span', { class: 'ext-browser-name', text: browser.name || browser.id }),
        h('span', { class: 'ext-browser-sep', 'aria-hidden': 'true', text: '·' }),
        h('span', { class: 'ext-browser-state', text: view.label }));
    });
  }
  host.replaceChildren(...rows);
}

function renderInstallButton() {
  const button = el('ext-install');
  const status = ext.status;
  const autoOff = status?.auto_supported === false || (status && !installedBrowsers(status).length);
  setHidden(el('ext-cta'), Boolean(autoOff));
  const name = subjectName(status) || 'Tarayıcı';
  const done = allLoaded(status) || (installedBrowsers(status).length > 0 && installedBrowsers(status)
    .every(b => ['loaded', 'restarted'].includes(browserState(b, { restarted: ext.restarted.has(b.id) }).key)));
  let label = installLabel(status);
  if (ext.busy === 'installing') label = 'Ekleniyor…';
  else if (ext.busy === 'restarting') label = `${name} yeniden başlatılıyor…`;
  else if (done) label = 'Yeniden ayarla';
  setText(el('ext-install-label'), label);
  button.disabled = Boolean(ext.busy);
  button.classList.toggle('btn-primary', !done || Boolean(ext.busy));
  button.classList.toggle('btn-secondary', done && !ext.busy);
  button.classList.toggle('spin', Boolean(ext.busy));
  setIcon(button.querySelector('.i'), ext.busy ? 'loader' : done ? 'retry' : 'puzzle');
  button.setAttribute('aria-busy', ext.busy ? 'true' : 'false');
  let hint = 'Tek tık yeter: tarayıcı bundan sonra her açılışta uzantıyı kendiliğinden yükler. İzin penceresi ya da ek adım yok.';
  if (ext.busy === 'restarting') hint = 'Açık sekmelerin geri yüklenecek. Bu birkaç saniye sürer.';
  else if (done) hint = 'Uzantı ekli ve çalışıyor. Bir sorun olursa bu düğmeyle yeniden ayarlayabilirsin.';
  setText(el('ext-cta-hint'), hint);
}

function renderManual() {
  const folder = extensionFolder();
  setText(el('ext-folder'), folder || 'Klasör yolu alınamadı');
  el('ext-copy').disabled = !folder;
  const status = ext.status;
  const autoOff = status?.auto_supported === false || (status && !installedBrowsers(status).length);
  setText(el('ext-manual-lead'), autoOff
    ? 'Bu bilgisayarda otomatik ekleme yapılamıyor. Uzantı bu klasörde; tarayıcıya bir kez göstermen yeterli:'
    : 'Uzantı bu klasörde. Tarayıcıya bir kez göstermen yeterli:');
  const browser = installedBrowsers(status)[0] || null;
  const steps = manualSteps(ext.manualSteps, folder, browser);
  el('ext-steps').replaceChildren(...steps.map((step, index) => h('li', {},
    h('span', { class: 'step', 'aria-hidden': 'true', text: String(index + 1) }),
    h('p', {}, ...splitStep(step, folder).map(part => {
      if (part.kind === 'text') return part.text;
      // The folder path gets its own line so it never wraps mid-word inside the sentence.
      if (part.kind === 'code' && part.text === folder) return h('code', { class: 'step-path', text: part.text });
      return h(part.kind, { text: part.text });
    })))));
  if (ext.forceManual || autoOff || ext.statusError) el('ext-manual').open = true;
}

function renderExtension() {
  setText(el('ext-version'), ext.info?.version ? `v${ext.info.version}` : '');
  const url = ext.info?.download_url;
  if (typeof url === 'string' && url.startsWith('/api/')) el('ext-zip').href = url;
  renderBrowserRows();
  renderInstallButton();
  renderManual();
}

async function openExtensionsPage() {
  const button = el('ext-open');
  button.disabled = true;
  try {
    const folder = extensionFolder();
    // Copy first: once the browser window opens, this window loses focus and clipboard access.
    const copied = folder ? await copyText(folder) : false;
    const browser = installedBrowsers(ext.status)[0];
    const result = await post('/api/extension/open-browser', browser ? { browser: browser.id } : {});
    if (!copied && result?.folder) await copyText(result.folder);
    toast(copied ? 'Uzantılar sayfası açılıyor. Klasör yolu panoya kopyalandı — adımları izle.' : 'Uzantılar sayfası açılıyor. Klasör yolunu buradan kopyalayabilirsin.', { type: 'success', timeout: 7000 });
  } catch (error) {
    toastError(error);
  } finally {
    button.disabled = false;
  }
}

export function initSettingsView() {
  fillSelect(el('set-video-format'), VIDEO_FORMATS);
  fillSelect(el('set-video-height'), VIDEO_HEIGHTS);
  fillSelect(el('set-yt-browser'), YOUTUBE_BROWSERS);
  fillSelect(el('set-name-style'), FILENAME_STYLES);
  fillSelect(el('set-sponsor'), SPONSORBLOCK);
  fillSelect(el('set-model'), MODELS.map(m => ({ id: m.id, label: `${m.label} (${m.id})` })));
  fillSelect(el('set-language'), LANGUAGES);
  fillSelect(el('set-profile'), PROFILES);
  kindControl = segmented(el('set-kind'), { onChange: value => save({ download: { media_kind: value } }) });
  themeControl = segmented(el('set-theme'), { onChange: value => setTheme(value) });

  el('set-connections').addEventListener('input', event => {
    setText(el('set-connections-out'), event.target.value);
    save({ download: { connections: clampInt(event.target.value, 1, 16, 8) } });
  });
  el('set-concurrent').addEventListener('input', event => {
    setText(el('set-concurrent-out'), event.target.value);
    save({ download: { max_concurrent: clampInt(event.target.value, 1, 8, 3) } });
  });
  el('set-speed').addEventListener('change', event => {
    const value = clampInt(event.target.value, 0, 10000000, 0);
    event.target.value = String(value);
    save({ download: { speed_limit_kbps: value } });
  });
  el('set-folder').addEventListener('change', event => save({ download: { folder: event.target.value.trim() } }));
  el('set-sort').addEventListener('change', event => save({ download: { sort_into_folders: event.target.checked } }));
  el('set-video-format').addEventListener('change', event => save({ download: { video_format: event.target.value } }));
  el('set-video-height').addEventListener('change', event => save({ download: { video_height: Number(event.target.value) || 0 } }));
  el('set-progress-window').addEventListener('change', event => save({ ui: { show_progress_window: event.target.checked } }));
  el('set-close-window').addEventListener('change', event => save({ ui: { close_window_on_complete: event.target.checked } }));
  el('set-notify').addEventListener('change', event => save({ download: { notify_on_complete: event.target.checked } }));
  el('set-clipboard').addEventListener('change', event => save({ download: { monitor_clipboard: event.target.checked } }));
  el('set-clamav').addEventListener('change', event => save({ download: { scan_with_clamav: event.target.checked } }));
  el('set-ask-folder').addEventListener('change', event => save({ download: { ask_folder: event.target.checked } }));
  el('set-save-transcript').addEventListener('change', event => save({ download: { save_transcript: event.target.checked } }));
  el('set-save-audio').addEventListener('change', event => save({ download: { save_audio_too: event.target.checked } }));
  el('set-whisper').addEventListener('change', event => save({ download: { whisper_fallback: event.target.checked } }));
  el('set-yt-browser').addEventListener('change', event => save({ download: { youtube_browser: event.target.value } }));
  el('set-yt-delay').addEventListener('input', event => {
    setText(el('set-yt-delay-out'), `${event.target.value} sn`);
    save({ download: { youtube_delay: clampInt(event.target.value, 0, 120, 0) } });
  });
  el('set-name-style').addEventListener('change', event => save({ download: { filename_style: event.target.value } }));
  el('set-sponsor').addEventListener('change', event => save({ download: { sponsorblock: event.target.value } }));
  for (const [id, key] of FINE_SWITCHES) {
    el(id).addEventListener('change', event => save({ download: { [key]: event.target.checked } }));
  }
  el('set-folder-pick').addEventListener('click', async () => {
    const button = el('set-folder-pick');
    button.disabled = true;
    try {
      const path = await pickFolder(el('set-folder').value.trim(), 'Varsayılan indirme klasörünü seç');
      if (path === undefined) {
        el('set-folder').focus();
        return;
      }
      if (path) {
        el('set-folder').value = path;
        save({ download: { folder: path } });
      }
    } finally {
      button.disabled = false;
    }
  });
  el('set-sched-open').addEventListener('click', () => openSchedulerDialog());
  on('health', renderHealthNotes);
  on('settings-saved', renderSchedulerCard);

  el('set-capture').addEventListener('change', event => save({ capture: { enabled: event.target.checked } }));
  el('set-min-size').addEventListener('change', event => {
    const value = clampInt(event.target.value, 0, 100000, 1);
    event.target.value = String(value);
    save({ capture: { min_size_mb: value } });
  });
  el('set-skip').addEventListener('change', event => {
    const list = parseExtensions(event.target.value);
    event.target.value = list.join(', ');
    save({ capture: { skip_extensions: list } });
  });

  const saveTranscribe = () => { renderModelNote(); save(transcribePayload(transcribeValues())); };
  for (const id of ['set-model', 'set-language', 'set-profile']) el(id).addEventListener('change', saveTranscribe);
  el('set-hotwords').addEventListener('input', saveTranscribe);

  el('ext-install').addEventListener('click', () => runInstallFlow());
  el('ext-open').addEventListener('click', openExtensionsPage);
  el('ext-copy').addEventListener('click', async () => {
    const folder = extensionFolder();
    if (!folder) return;
    if (await copyText(folder)) toast('Klasör yolu panoya kopyalandı.', { type: 'success' });
    else toast('Panoya erişilemedi; yolu seçip Ctrl+C ile kopyala.', { type: 'error' });
  });
  on('extension', renderExtension);
  on('extension-fallback', () => {
    el('ext-manual').open = true;
    if (state.view === 'settings') el('ext-card').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  renderExtension();

  on('settings', syncFromSettings);
  on('theme', value => themeControl?.set(value));
  on('settings-saved', () => setText(el('settings-save-state'), 'Kaydedildi ✓'));
  on('settings-error', () => setText(el('settings-save-state'), 'Kaydedilemedi'));
  syncFromSettings();
}

export function showSettingsView() {
  syncFromSettings();
  if (!ext.info) loadExtensionInfo();
  if (!ext.busy) refreshExtensionStatus();
}
