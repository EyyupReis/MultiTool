// Pure helpers for the mini download window (no DOM): stats derivation, segment/bar
// layout, connection rows, quality labels (contract §1), sparkline math, poll timing.
// Imported by the window modules and by tests/test_mini.cjs.

import { formatBytes, formatPercent } from '../format.js';
import { progressPercent, STATUS_LABELS, ACTIVE_STATUSES } from '../logic/downloads.js';

export const MB = 1024 * 1024;

function num(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/* ───────────── status ───────────── */

export const STATUS_TONES = {
  queued: 'neutral',
  probing: 'accent',
  downloading: 'accent',
  paused: 'warning',
  merging: 'info',
  completed: 'success',
  failed: 'danger',
  cancelled: 'neutral',
};

export function statusLabel(record) {
  if (!record) return '';
  if (record.status === 'paused' && record.in_queue) {
    const pos = num(record.queue_position);
    return pos ? `Kuyrukta · ${pos}. sıra` : 'Kuyrukta';
  }
  return STATUS_LABELS[record.status] || record.status || '';
}

export function statusTone(record) {
  if (record?.status === 'paused' && record.in_queue) return 'neutral';
  return STATUS_TONES[record?.status] || 'neutral';
}

export const CATEGORY_LABELS = {
  video: 'Video', audio: 'Ses', document: 'Belge', archive: 'Arşiv',
  program: 'Program', image: 'Resim', other: 'Diğer',
};

export function categoryLabel(category) {
  return CATEGORY_LABELS[category] || CATEGORY_LABELS.other;
}

/** "https://www.example.org/a/b" → "example.org" (www. stripped). */
export function hostOf(url) {
  try {
    return new URL(String(url)).hostname.replace(/^www\./i, '');
  } catch {
    return '';
  }
}

/* ───────────── progress & stats ───────────── */

/** Fragment counter for media items, or null. */
export function fragmentInfo(record) {
  const f = record?.fragments;
  const total = num(f?.total);
  if (!f || !total || total <= 0) return null;
  const done = Math.min(total, Math.max(0, num(f.done) ?? 0));
  return { done, total, text: `Parça ${done}/${total}` };
}

/** 0..100 or null. Falls back to the fragment ratio for media items of unknown size. */
export function overallPercent(record) {
  const byBytes = progressPercent(record);
  if (byBytes !== null) return byBytes;
  const frag = fragmentInfo(record);
  return frag ? (frag.done / frag.total) * 100 : null;
}

/** Seconds since start (server value first, else started_at → finished_at/now). */
export function elapsedSeconds(record, nowMs = Date.now()) {
  const direct = num(record?.elapsed_seconds);
  if (direct !== null && direct >= 0) return direct;
  const started = Date.parse(record?.started_at || '');
  if (!Number.isFinite(started)) return null;
  const finished = Date.parse(record?.finished_at || '');
  const end = Number.isFinite(finished) ? finished : nowMs;
  return Math.max(0, (end - started) / 1000);
}

export function averageSpeed(record, nowMs = Date.now()) {
  const direct = num(record?.average_speed_bps);
  if (direct !== null && direct >= 0) return direct;
  const elapsed = elapsedSeconds(record, nowMs);
  const done = num(record?.downloaded_bytes) ?? 0;
  if (!elapsed || elapsed < 1 || done <= 0) return null;
  return done / elapsed;
}

export function remainingSeconds(record) {
  if (record?.status === 'completed') return 0;
  const direct = num(record?.eta_seconds);
  if (direct !== null && direct >= 0) return direct;
  const total = num(record?.total_bytes);
  const done = num(record?.downloaded_bytes) ?? 0;
  const speed = num(record?.speed_bps) ?? 0;
  if (!total || speed <= 0) return null;
  return Math.max(0, (total - done) / speed);
}

/** Elapsed time words: 0 → "0 sn", 125 → "2 dk 5 sn", 3725 → "1 sa 2 dk". */
export function formatElapsed(seconds, fallback = '—') {
  const n = num(seconds);
  if (n === null || n < 0) return fallback;
  const total = Math.floor(n);
  if (total < 60) return `${total} sn`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) {
    const rest = total % 60;
    return rest ? `${minutes} dk ${rest} sn` : `${minutes} dk`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} sa ${rest} dk` : `${hours} sa`;
}

/** "active/total" connections. Total = segment count when known, else configured connections. */
export function connectionCounts(record) {
  const segments = Array.isArray(record?.segments) ? record.segments : [];
  let active = num(record?.active_connections);
  if (active === null) active = segments.filter(s => s.active).length;
  if (record?.status !== 'downloading') active = 0;
  const total = num(record?.connections) || segments.length || 1;
  return { active, total, text: `${active}/${total}` };
}

export function resumableText(record) {
  if (record?.resumable === true) return 'Evet';
  if (record?.resumable === false) return 'Hayır';
  return 'Bilinmiyor';
}

/** Short big-number percent for the hero ("%45,2"), or null when unknown. */
export function heroPercent(record) {
  const p = overallPercent(record);
  return p === null ? null : formatPercent(p);
}

/** document.title so the taskbar shows progress: "%45 · film.mkv". */
export function windowTitle(record, name) {
  const file = name || 'İndirme';
  if (!record) return file;
  switch (record.status) {
    case 'completed': return `Tamamlandı · ${file}`;
    case 'failed': return `Hata · ${file}`;
    case 'cancelled': return `İptal · ${file}`;
    case 'merging': return `Birleştiriliyor · ${file}`;
    default: {
      const p = overallPercent(record);
      if (p === null) {
        const done = num(record.downloaded_bytes);
        return done ? `${formatBytes(done)} · ${file}` : file;
      }
      const pct = `%${Math.floor(p)}`;
      return record.status === 'paused' ? `${pct} (duraklatıldı) · ${file}` : `${pct} · ${file}`;
    }
  }
}

/** Heuristic: does the error look like an expired/forbidden signed link? */
export function looksExpired(record) {
  const text = `${record?.error || ''} ${record?.message || ''}`;
  return /\b(401|403|410)\b|expired|forbidden|gone|süres[iı]|erişim reddedildi|yetki/i.test(text);
}

/* ───────────── segments ───────────── */

function cleanSegments(segments) {
  return (Array.isArray(segments) ? segments : [])
    .map(s => ({
      start: num(s?.start), end: num(s?.end), done: Math.max(0, num(s?.done) ?? 0),
      active: Boolean(s?.active), speed: num(s?.speed_bps),
    }))
    .filter(s => s.start !== null && s.end !== null && s.end >= s.start)
    .sort((a, b) => a.start - b.start);
}

export const SEGMENT_STATE_LABELS = { active: 'etkin', done: 'bitti', waiting: 'bekliyor' };

/** Rows for the "Bağlantılar" table. */
export function segmentRows(record) {
  const downloading = record?.status === 'downloading';
  return cleanSegments(record?.segments).map((s, i) => {
    const span = s.end - s.start + 1;
    const done = Math.min(span, s.done);
    let state = 'waiting';
    if (done >= span || record?.status === 'completed') state = 'done';
    else if (s.active && downloading) state = 'active';
    return {
      index: i + 1,
      start: s.start, end: s.end, span, done,
      ratio: span ? done / span : 0,
      speed: state === 'active' ? s.speed : null,
      state,
      stateLabel: SEGMENT_STATE_LABELS[state],
    };
  });
}

const mbFormat = new Intl.NumberFormat('tr-TR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** Byte range [start, end] (inclusive) → "0,0–230,0". Always MB, one decimal. */
export function formatRangeMB(start, end) {
  return `${mbFormat.format(start / MB)}–${mbFormat.format((end + 1) / MB)}`;
}

/**
 * Bar model in percent of the file. mode: segments|single|complete|indeterminate.
 * parts: [{left, width, done (0..1), state: active|done|waiting}]
 */
export function barModel(record) {
  if (record?.status === 'completed') {
    return { mode: 'complete', parts: [{ left: 0, width: 100, done: 1, state: 'done' }] };
  }
  const rows = segmentRows(record);
  if (rows.length && !fragmentInfo(record)) {
    let total = num(record?.total_bytes);
    const maxEnd = rows[rows.length - 1].end + 1;
    if (!total || total <= 0) total = maxEnd;
    total = Math.max(total, maxEnd);
    return {
      mode: 'segments',
      parts: rows.map(r => ({
        left: (r.start / total) * 100,
        width: (r.span / total) * 100,
        done: r.ratio,
        state: r.state,
      })),
    };
  }
  const p = overallPercent(record);
  if (p === null) return { mode: 'indeterminate', parts: [] };
  const state = p >= 100 ? 'done' : (record?.status === 'downloading' || record?.status === 'merging') ? 'active' : 'waiting';
  return { mode: 'single', parts: [{ left: 0, width: 100, done: p / 100, state }] };
}

/* ───────────── quality labels (contract §1) ───────────── */

const HEIGHT_NAMES = { 4320: '8K', 2160: '4K', 1440: '2K', 1080: 'Full HD', 720: 'HD' };

/** (1080, 60) → "1080p60 · Full HD"; (480, 30) → "480p". */
export function qualityLabel(height, fps) {
  const hgt = Math.round(num(height) ?? 0);
  const rate = num(fps) ?? 0;
  const base = `${hgt}p${rate >= 50 ? Math.round(rate) : ''}`;
  return HEIGHT_NAMES[hgt] ? `${base} · ${HEIGHT_NAMES[hgt]}` : base;
}

function bestAudioSize(probe) {
  const audio = (probe?.audio || []).filter(a => a && !a.contains_video);
  if (!audio.length) return 0;
  const best = [...audio].sort((a, b) =>
    (num(b.abr) ?? 0) - (num(a.abr) ?? 0) || (num(b.filesize) ?? 0) - (num(a.filesize) ?? 0))[0];
  return num(best.filesize) ?? 0;
}

/**
 * Video quality options: unique heights, best first. First option "En iyi (…)" = 0.
 * Each: {height, label, size (bytes|null), sizeText ("~1,2 GB"|"")}.
 */
export function videoQualityOptions(probe) {
  const byHeight = new Map();
  for (const v of probe?.video || []) {
    // The shorter side names the quality, so vertical 1080×1920 is 1080p too.
    const tall = Math.round(num(v?.height) ?? 0);
    const wide = Math.round(num(v?.width) ?? 0);
    const height = wide > 0 && tall > 0 ? Math.min(wide, tall) : tall;
    if (height <= 0 || height > 8640) continue;
    const entry = byHeight.get(height) || { height, fps: 0, video: 0, hasAudio: false };
    entry.fps = Math.max(entry.fps, num(v.fps) ?? 0);
    const size = num(v.filesize) ?? 0;
    if (size > entry.video) {
      entry.video = size;
      entry.hasAudio = Boolean(v.has_audio);
    }
    byHeight.set(height, entry);
  }
  const audio = bestAudioSize(probe);
  const rows = [...byHeight.values()].sort((a, b) => b.height - a.height).map(e => {
    const size = e.video > 0 ? e.video + (e.hasAudio ? 0 : audio) : null;
    return { height: e.height, label: qualityLabel(e.height, e.fps), size, sizeText: size ? `~${formatBytes(size)}` : '' };
  });
  const top = rows[0];
  const best = top
    ? { height: 0, label: `En iyi (${top.label})`, size: top.size, sizeText: top.sizeText }
    : { height: 0, label: 'En iyi kalite', size: null, sizeText: '' };
  return [best, ...rows];
}

/** Preselect: exact settings height when offered, else 0 ("En iyi"). */
export function pickQuality(options, preferred) {
  const h = Math.round(num(preferred) ?? 0);
  return options.some(o => o.height === h) ? h : 0;
}

export const CONTAINERS = [
  { id: 'mp4', label: 'MP4' },
  { id: 'mkv', label: 'MKV' },
  { id: 'webm', label: 'WebM' },
  { id: 'auto', label: 'Otomatik' },
];

/** POST /api/downloads body for the add window. */
export function buildAddRequest({ url, probe, filename, kind, height, container, connections, start, failed }) {
  const body = {
    url,
    page_url: '',
    source: 'app',
    start: Boolean(start),
    connections: clampInt(connections, 1, 16, 8),
    open_window: false,
  };
  if (failed || !probe) {
    body.mode = 'auto';
    return body;
  }
  if (probe.direct) {
    body.mode = 'file';
    const name = String(filename || '').trim();
    if (name) body.filename = name;
    return body;
  }
  body.mode = 'media';
  body.media = kind === 'audio'
    ? { kind: 'audio', audio_format: 'auto', format_id: '' }
    : {
      kind: 'video',
      audio_format: 'auto',
      video_format: CONTAINERS.some(c => c.id === container) ? container : 'mp4',
      video_height: clampInt(height, 0, 8640, 0),
      format_id: '',
    };
  return body;
}

export function clampInt(value, min, max, fallback) {
  const n = Math.round(Number(value));
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

/** Validate the KB/s limit input. Returns integer 1..10_000_000 or null when invalid/empty. */
export function parseLimit(text) {
  const cleaned = String(text ?? '').trim().replace(/\s/g, '').replace(',', '.');
  if (!cleaned) return null;
  const n = Number(cleaned);
  if (!Number.isFinite(n) || n <= 0) return null;
  return Math.min(10_000_000, Math.max(1, Math.round(n)));
}

/** Media duration → "52:00" / "1:02:05". */
export function formatDurationClock(seconds) {
  const total = Math.max(0, Math.round(num(seconds) ?? 0));
  if (!total) return '';
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = h ? String(m).padStart(2, '0') : String(m);
  return `${h ? `${h}:` : ''}${mm}:${String(s).padStart(2, '0')}`;
}

/** Filename guess from a URL path ("…/a%20b.zip?x" → "a b.zip"). */
export function filenameFromUrl(url) {
  try {
    const u = new URL(url);
    return decodeURIComponent(u.pathname.split('/').filter(Boolean).pop() || '') || u.hostname;
  } catch {
    return '';
  }
}

/* ───────────── sparkline ───────────── */

export const GRAPH_WINDOW_MS = 60_000;

/** Append a sample and drop those older than the window (one older point kept for the left edge). */
export function pushSample(samples, t, value, windowMs = GRAPH_WINDOW_MS) {
  const next = [...samples, { t, v: Math.max(0, num(value) ?? 0) }];
  const cutoff = t - windowMs;
  let first = 0;
  while (first < next.length - 1 && next[first + 1].t <= cutoff) first += 1;
  return next.slice(first);
}

/** Round up to 1/2/2.5/5 × 10^n for a stable axis ceiling. */
export function niceCeil(value) {
  const v = num(value) ?? 0;
  if (v <= 0) return 1;
  const exp = 10 ** Math.floor(Math.log10(v));
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (v <= step * exp + 1e-9) return step * exp;
  }
  return 10 * exp;
}

/**
 * Geometry for the speed graph in CSS pixels.
 * Returns {points:[[x,y]], max, peak, current, baseline}.
 */
export function sparkline(samples, { now, width, height, windowMs = GRAPH_WINDOW_MS, padTop = 4, padBottom = 1 }) {
  const visible = samples.filter(s => s.t >= now - windowMs - 5000);
  const inWindow = visible.filter(s => s.t >= now - windowMs);
  const peak = inWindow.reduce((m, s) => Math.max(m, s.v), 0);
  const max = niceCeil(peak * 1.12);
  const baseline = height - padBottom;
  const usable = Math.max(1, baseline - padTop);
  const points = visible.map(s => {
    const x = ((s.t - (now - windowMs)) / windowMs) * width;
    const y = baseline - (Math.min(s.v, max) / max) * usable;
    return [Math.max(0, Math.min(width, x)), y];
  });
  const current = samples.length ? samples[samples.length - 1].v : 0;
  return { points, max, peak, current, baseline };
}

/* ───────────── polling ───────────── */

export const POLL_ACTIVE_MS = 500;
export const POLL_IDLE_MS = 3000;
export const POLL_BUSY_MS = 1000;
export const POLL_OFFLINE_MS = 2000;

export function pollDelay(record, { offline = false } = {}) {
  if (offline) return POLL_OFFLINE_MS;
  if (!record) return POLL_IDLE_MS;
  if (ACTIVE_STATUSES.has(record.status)) return POLL_ACTIVE_MS;
  if (record.checksum?.status === 'running' || record.scan?.status === 'running') return POLL_BUSY_MS;
  return POLL_IDLE_MS;
}
