// Pure settings helpers: option catalogs, validation, deep merge and a debounced patch queue.

export const MODELS = [
  { id: 'tiny', label: 'Deneme', size: '~75 MB', note: 'Kısa denemeler için; daha çok hata yapabilir.' },
  { id: 'turbo', label: 'Hızlı', size: '~1,6 GB', note: 'Hız odaklı; donanıma göre değişir.' },
  { id: 'small', label: 'Dengeli', size: '~460 MB', note: 'İşlemci için dengeli başlangıç.' },
  { id: 'medium', label: 'Detaylı', size: '~1,5 GB', note: 'Daha doğru, daha yavaş.' },
  { id: 'large-v3', label: 'En detaylı', size: '~3 GB', note: 'En kapsamlı; işlemcide yavaş çalışabilir.' },
];
export const MODEL_IDS = new Set(MODELS.map(m => m.id));

export const LANGUAGES = [
  { id: 'tr', label: 'Türkçe' },
  { id: 'en', label: 'İngilizce' },
  { id: 'auto', label: 'Otomatik algıla' },
];

export const PROFILES = [
  { id: 'lecture', label: 'Ders anlatımı', note: 'Uzun kayıtlar, akıcı metin' },
  { id: 'verbatim', label: 'Kelimesi kelimesine', note: 'Konuşmayı olduğu gibi korur' },
];

export const VIDEO_FORMATS = [
  { id: 'auto', label: 'Otomatik' },
  { id: 'mp4', label: 'MP4' },
  { id: 'mkv', label: 'MKV' },
  { id: 'webm', label: 'WebM' },
];

/** Default video quality choices (contract §1 labels). 0 = best available. */
export const VIDEO_HEIGHTS = [
  { id: 0, label: 'En iyi' },
  { id: 4320, label: '4320p · 8K' },
  { id: 2160, label: '2160p · 4K' },
  { id: 1440, label: '1440p · 2K' },
  { id: 1080, label: '1080p · Full HD' },
  { id: 720, label: '720p · HD' },
  { id: 480, label: '480p' },
  { id: 360, label: '360p' },
];

/** Whose YouTube session may be used (opt-in); the server reads it only for youtube.com. */
export const YOUTUBE_BROWSERS = [
  { id: 'none', label: 'Oturumsuz (varsayılan)' },
  { id: 'brave', label: 'Brave' },
  { id: 'brave-origin', label: 'Brave Origin' },
  { id: 'chrome', label: 'Chrome' },
  { id: 'chromium', label: 'Chromium' },
  { id: 'edge', label: 'Edge' },
  { id: 'firefox', label: 'Firefox' },
  { id: 'vivaldi', label: 'Vivaldi' },
  { id: 'opera', label: 'Opera' },
];

export const FILENAME_STYLES = [
  { id: 'title', label: 'Başlık' },
  { id: 'channel_title', label: 'Kanal - Başlık' },
  { id: 'date_title', label: 'Tarih Başlık' },
  { id: 'title_id', label: 'Başlık [video kimliği]' },
];

export const SPONSORBLOCK = [
  { id: 'off', label: 'Kapalı' },
  { id: 'mark', label: 'Bölüm olarak işaretle' },
];

export const DEFAULT_SETTINGS = Object.freeze({
  transcribe: { model: 'small', language: 'tr', transcription_profile: 'lecture', hotwords: '' },
  download: {
    connections: 8, max_concurrent: 3, media_kind: 'video', audio_format: 'auto',
    video_format: 'mp4', video_height: 0, speed_limit_kbps: 0, sort_into_folders: false,
    notify_on_complete: true, scan_with_clamav: false, monitor_clipboard: true,
    folder: '', ask_folder: true, last_folder: '', save_transcript: false, save_audio_too: false,
    whisper_fallback: true, youtube_browser: 'none', youtube_auto_pace: true, youtube_delay: 0, skip_downloaded: true,
    list_subfolder: true, list_numbered: true, filename_style: 'title', embed_metadata: true,
    embed_cover: false, sponsorblock: 'off',
  },
  capture: { enabled: true, min_size_mb: 1, skip_extensions: ['html', 'htm', 'php', 'json', 'xml', 'txt'] },
  ui: { theme: 'dark', last_view: 'downloads', show_progress_window: true, close_window_on_complete: false },
  scheduler: { enabled: false, start_time: '', stop_time: '', days: [0, 1, 2, 3, 4, 5, 6], after_done: 'none' },
});

export function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Recursive merge: objects merge, everything else (arrays included) replaces. */
export function deepMerge(base, patch) {
  if (!isPlainObject(base)) return isPlainObject(patch) ? deepMerge({}, patch) : patch;
  const result = { ...base };
  for (const [key, value] of Object.entries(patch || {})) {
    result[key] = isPlainObject(value) && isPlainObject(base[key]) ? deepMerge(base[key], value) : value;
  }
  return result;
}

export function clampInt(value, min, max, fallback) {
  const number = Math.round(Number(value));
  if (!Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

/** Normalize transcription options into the exact PUT /api/settings payload. */
export function transcribePayload(values) {
  const model = MODEL_IDS.has(values?.model) ? values.model : 'small';
  const language = LANGUAGES.some(l => l.id === values?.language) ? values.language : 'tr';
  const profile = PROFILES.some(p => p.id === values?.transcription_profile) ? values.transcription_profile : 'lecture';
  const hotwords = String(values?.hotwords ?? '').trim().slice(0, 2000);
  return { transcribe: { model, language, transcription_profile: profile, hotwords } };
}

/** "mp4, .HTML  exe" → ["mp4", "html", "exe"]. */
export function parseExtensions(text) {
  const seen = new Set();
  for (const part of String(text || '').split(/[\s,;]+/)) {
    const ext = part.trim().replace(/^\.+/, '').toLowerCase();
    if (ext && /^[a-z0-9]{1,12}$/.test(ext)) seen.add(ext);
  }
  return [...seen];
}

/**
 * Debounced patch queue: queue() merges partial settings and sends them once after
 * `delay` ms of quiet. flush() sends immediately. `send` returns a promise.
 */
export function createPatchQueue(send, { delay = 400, setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  let pending = null;
  let timer = null;
  const fire = () => {
    timer = null;
    const payload = pending;
    pending = null;
    return payload ? send(payload) : Promise.resolve(null);
  };
  return {
    queue(patch) {
      pending = deepMerge(pending || {}, patch);
      if (timer !== null) clearTimer(timer);
      timer = setTimer(fire, delay);
    },
    flush() {
      if (timer !== null) clearTimer(timer);
      return fire();
    },
    pending() {
      return pending;
    },
  };
}
