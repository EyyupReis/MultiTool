/*
 * Pure helpers shared by the service worker, the popup and the tests.
 * Nothing in this file touches `chrome` or the network.
 */

export const API_BASE = 'http://127.0.0.1:8765';
export const NATIVE_HOST = 'com.multitool.bridge';

/** Model labels — identical in the app UI and the extension. */
export const MODEL_LABELS = Object.freeze({
  tiny: 'Deneme',
  turbo: 'Hızlı',
  small: 'Dengeli',
  medium: 'Detaylı',
  'large-v3': 'En detaylı',
});

export function modelLabel(model) {
  if (!model) return '';
  return MODEL_LABELS[model] || String(model);
}

export const STATUS_LABELS = Object.freeze({
  queued: 'Sırada',
  probing: 'İnceleniyor',
  downloading: 'İndiriliyor',
  paused: 'Duraklatıldı',
  merging: 'Birleştiriliyor',
  completed: 'Tamamlandı',
  failed: 'Başarısız',
  cancelled: 'İptal edildi',
});

export const VIDEO_FORMATS = Object.freeze([
  {value: 'mp4', label: 'MP4'},
  {value: 'mkv', label: 'MKV'},
  {value: 'webm', label: 'WebM'},
  {value: 'auto', label: 'Otomatik'},
]);

/** Returns the normalised href for http(s) URLs without credentials, else null. */
export function httpUrl(value, base) {
  if (typeof value !== 'string' || !value.trim()) return null;
  try {
    const url = new URL(value.trim(), base);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    if (url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

const CHANNEL_PATH = /^\/(?:@[^/]+|(?:channel|c|user)\/[^/]+)/;

/** Channel root / playlist address of a YouTube page (watch pages with list= too), else null. */
export function youtubeList(value) {
  const href = httpUrl(value);
  if (!href) return null;
  const url = new URL(href);
  if (!/(^|\.)youtube\.com$/.test(url.hostname)) return null;
  const list = url.searchParams.get('list') || '';
  if (url.pathname === '/playlist' || url.pathname === '/watch') {
    // WL / LL = private lists; RD… = a mix, which only exists around a video.
    if (!/^[A-Za-z0-9_-]{2,64}$/.test(list) || /^(WL|LL)$/.test(list)) return null;
    if (list.startsWith('RD')) {
      const video = url.searchParams.get('v') || '';
      return url.pathname === '/watch' && /^[A-Za-z0-9_-]{11}$/.test(video)
        ? `https://www.youtube.com/watch?v=${video}&list=${list}` : null;
    }
    return `https://www.youtube.com/playlist?list=${list}`;
  }
  const match = CHANNEL_PATH.exec(url.pathname);
  return match ? `https://www.youtube.com${match[0]}` : null;
}

export function isLocalHost(hostname) {
  const host = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
  return (
    host === 'localhost' ||
    host.endsWith('.localhost') ||
    host === '::1' ||
    host === '0.0.0.0' ||
    /^127\./.test(host)
  );
}

/** Last path component of a POSIX or Windows path. */
export function basename(path) {
  return String(path || '').split(/[\\/]/).pop() || '';
}

/** Lower-case extension without the dot ("" when there is none). */
export function fileExtension(name) {
  const base = basename(name);
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return '';
  return base.slice(dot + 1).toLowerCase();
}

/** Decoded last path segment of a URL ("" for "/" or invalid URLs). */
export function urlFilename(url) {
  try {
    const segment = new URL(url).pathname.split('/').pop() || '';
    try {
      return decodeURIComponent(segment);
    } catch {
      return segment;
    }
  } catch {
    return '';
  }
}

/** Filename hint for a chrome.downloads.DownloadItem. */
export function filenameHint(item) {
  return basename(item?.filename) || urlFilename(item?.finalUrl || item?.url || '');
}

/** chrome.cookies.Cookie[] → "name=value; name2=value2". */
export function cookieHeader(cookies) {
  if (!Array.isArray(cookies)) return '';
  return cookies
    .filter((cookie) => cookie && typeof cookie.name === 'string')
    .map((cookie) => `${cookie.name}=${cookie.value ?? ''}`)
    .join('; ');
}

export function formatBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  const digits = unit === 0 || size >= 100 ? 0 : 1;
  return `${size.toFixed(digits).replace('.', ',')} ${units[unit]}`;
}

export function formatSpeed(bytesPerSecond) {
  const text = formatBytes(bytesPerSecond);
  return text ? `${text}/sn` : '';
}

export function formatEta(seconds) {
  const value = Math.round(Number(seconds));
  if (!Number.isFinite(value) || value < 0) return '';
  if (value < 60) return `${value} sn`;
  if (value < 3600) return `${Math.round(value / 60)} dk`;
  const hours = Math.floor(value / 3600);
  const minutes = Math.round((value % 3600) / 60);
  return minutes ? `${hours} sa ${minutes} dk` : `${hours} sa`;
}

/** Download progress in [0, 1], or null when the total is unknown. */
export function downloadProgress(record) {
  if (!record) return null;
  if (record.status === 'completed') return 1;
  const total = Number(record.total_bytes);
  const done = Number(record.downloaded_bytes) || 0;
  if (!Number.isFinite(total) || total <= 0) return null;
  return Math.max(0, Math.min(1, done / total));
}

/** Normalises GET /api/downloads (array or wrapped object). */
export function downloadList(payload) {
  if (Array.isArray(payload)) return payload;
  if (Array.isArray(payload?.downloads)) return payload.downloads;
  if (Array.isArray(payload?.items)) return payload.items;
  return [];
}

/** Largest audio-only stream size in a probe catalog (0 when unknown). */
export function bestAudioSize(probe) {
  const sizes = (probe?.audio || [])
    .filter((entry) => entry && !entry.contains_video)
    .map((entry) => Number(entry?.filesize) || 0)
    .filter((size) => size > 0);
  return sizes.length ? Math.max(...sizes) : 0;
}

export const MAX_VIDEO_HEIGHT = 8640;

const HEIGHT_NAMES = Object.freeze({4320: '8K', 2160: '4K', 1440: '2K', 1080: 'Full HD', 720: 'HD'});

/**
 * Quality label shared with the app UI: 2160 → "2160p · 4K",
 * 1080 @ 60 fps → "1080p60 · Full HD", 480 → "480p".
 */
export function qualityLabel(height, fps = 0) {
  const value = Math.round(Number(height) || 0);
  if (value <= 0) return '';
  const rate = Number(fps) || 0;
  const base = `${value}p${rate >= 50 ? Math.round(rate) : ''}`;
  const name = HEIGHT_NAMES[value];
  return name ? `${base} · ${name}` : base;
}

/** "~1,2 GB" or "" when the size is unknown. */
export function approxSize(bytes) {
  const text = formatBytes(bytes);
  return text ? `~${text}` : '';
}

/**
 * Video quality options from a POST /api/media/probe catalog: one entry per
 * real height, best first. Each option: {value: height, label, quality,
 * filesize}. Size = largest video stream at that height + best audio stream
 * (unless that video already carries audio). The first option is always
 * "En iyi (<top quality>)" with value 0, so a download works before (or
 * without) a probe.
 */
export function videoQualityOptions(probe) {
  const audio = bestAudioSize(probe);
  const byHeight = new Map();
  for (const entry of probe?.video || []) {
    // The shorter side names the quality: a vertical 1080×1920 Short is 1080p.
    const tall = Math.round(Number(entry?.height) || 0);
    const wide = Math.round(Number(entry?.width) || 0);
    const height = Math.min(MAX_VIDEO_HEIGHT, wide > 0 && tall > 0 ? Math.min(wide, tall) : tall);
    if (height <= 0) continue;
    const fps = Number(entry?.fps) || 0;
    const own = Number(entry?.filesize) || 0;
    const size = own > 0 ? own + (entry.has_audio ? 0 : audio) : 0;
    const slot = byHeight.get(height) || {height, fps: 0, filesize: 0};
    slot.fps = Math.max(slot.fps, fps);
    slot.filesize = Math.max(slot.filesize, size);
    byHeight.set(height, slot);
  }
  const options = [...byHeight.values()]
    .sort((a, b) => b.height - a.height)
    .map(({height, fps, filesize}) => {
      const quality = qualityLabel(height, fps);
      const size = approxSize(filesize);
      return {value: height, label: size ? `${quality} · ${size}` : quality, quality, filesize};
    });
  const top = options[0];
  const best = top
    ? {value: 0, label: `En iyi (${top.quality})`, quality: top.quality, filesize: top.filesize}
    : {value: 0, label: 'En iyi', quality: '', filesize: 0};
  return [best, ...options];
}

/** The only audio choice: best original stream, no re-encoding. */
export const AUDIO_LABEL = 'En iyi ses · özgün kalite';

/** Text shown for audio downloads ("En iyi ses · özgün kalite · ~4,0 MB"). */
export function audioSummary(probe) {
  const size = approxSize(bestAudioSize(probe));
  return size ? `${AUDIO_LABEL} · ${size}` : AUDIO_LABEL;
}

/** media object for an audio download: always the best original stream. */
export function audioMedia() {
  return {kind: 'audio', audio_format: 'auto', format_id: ''};
}

/** Body for POST /api/transcribe — deliberately no model: the server decides. */
export function transcribeBody({url, pageUrl = '', title = '', headers = {}, openApp = true}) {
  return {
    url,
    page_url: pageUrl || '',
    title: String(title || '').slice(0, 250),
    open_app: openApp,
    headers,
  };
}

/** Body for POST /api/downloads. */
export function downloadBody({
  url,
  pageUrl = '',
  filename = '',
  mode = 'auto',
  headers = {},
  media = null,
  source = 'extension',
  openApp = false,
}) {
  const body = {
    url,
    page_url: pageUrl || '',
    filename: filename || '',
    mode,
    headers,
    connections: null,
    media: null,
    source,
    open_app: openApp,
  };
  if (mode === 'media' && media) {
    const kind = media.kind === 'audio' ? 'audio' : 'video';
    // Audio has no format/quality choice (v3.1): best original stream.
    body.media =
      kind === 'audio'
        ? {kind, audio_format: 'auto', video_format: 'auto', video_height: 0, format_id: ''}
        : {
            kind,
            audio_format: 'auto',
            video_format: String(media.video_format || 'mp4'),
            video_height: Math.min(MAX_VIDEO_HEIGHT, Math.max(0, Math.round(Number(media.video_height) || 0))),
            format_id: String(media.format_id || ''),
          };
  }
  return body;
}

/* ------------------------------- v3.1 extras ------------------------------- */

export const DUPLICATE_MESSAGE = 'Bu dosya zaten indiriliyor';

const SECOND_LEVEL = new Set(['co', 'com', 'net', 'org', 'gov', 'edu', 'ac', 'gen', 'k12', 'bel', 'av', 'web', 'info', 'biz', 'ne', 'or', 'go']);

/**
 * Registrable-domain approximation used to compare hosts loosely:
 * "dl3.cdn.example.com" → "example.com", "files.uni.edu.tr" → "uni.edu.tr".
 * Accepts a hostname or a URL. IP addresses are returned as they are.
 */
export function hostFamily(value) {
  let host = String(value || '').trim().toLowerCase();
  if (!host) return '';
  if (host.includes('/')) {
    try {
      host = new URL(host).hostname.toLowerCase();
    } catch {
      return '';
    }
  }
  host = host.replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (/^[\d.]+$/.test(host) || host.includes(':')) return host;
  const labels = host.split('.').filter(Boolean);
  if (labels.length <= 2) return labels.join('.');
  const tld = labels[labels.length - 1];
  const second = labels[labels.length - 2];
  const take = tld.length === 2 && SECOND_LEVEL.has(second) ? 3 : 2;
  return labels.slice(-take).join('.');
}

export function sameHostFamily(a, b) {
  const left = hostFamily(a);
  return !!left && left === hostFamily(b);
}

/**
 * File name normalised for matching: lower case, trimmed, without the
 * " (1)" / "(2)" copy suffix browsers and MultiTool add on collisions and
 * without a partial-download suffix.
 */
export function normalizeFilename(name) {
  let base = basename(name).trim().toLowerCase();
  base = base.replace(/\.(crdownload|part|mtpart|download|partial)$/i, '');
  const dot = base.lastIndexOf('.');
  const stem = dot > 0 ? base.slice(0, dot) : base;
  const ext = dot > 0 ? base.slice(dot) : '';
  return `${stem.replace(/\s*\(\d+\)$/, '').trim()}${ext}`;
}

const QUEUE_WAITING = new Set(['paused', 'queued']);
const QUEUE_RUNNING = new Set(['probing', 'downloading', 'merging']);

/** Queue state for the popup from GET /api/downloads records. */
export function queueSummary(records) {
  let waiting = 0;
  let running = 0;
  for (const record of Array.isArray(records) ? records : []) {
    if (!record?.in_queue) continue;
    if (QUEUE_RUNNING.has(record.status)) running += 1;
    else if (QUEUE_WAITING.has(record.status)) waiting += 1;
  }
  let text = 'Kuyruk boş';
  if (waiting || running) {
    text = ['Kuyruk', running && `${running} çalışıyor`, waiting && `${waiting} bekliyor`]
      .filter(Boolean)
      .join(' · ')
      .replace('Kuyruk · ', 'Kuyruk: ');
  }
  return {waiting, running, text};
}

/** "Bugün 3,2 GB indirildi" from GET /api/stats. */
export function statsLine(stats) {
  if (!stats || typeof stats !== 'object') return '';
  const today = formatBytes(stats.today_bytes);
  return today ? `Bugün ${today} indirildi` : 'Bugün henüz indirme yok';
}
