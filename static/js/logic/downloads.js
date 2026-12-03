// Pure download-manager logic: statuses, filters, segment bar math, probe quality lists.
// No DOM access so it can be unit-tested in node.

import { formatBytes, formatSpeed } from '../format.js';

export const STATUS_LABELS = {
  queued: 'Sırada',
  probing: 'İnceleniyor',
  downloading: 'İndiriliyor',
  paused: 'Duraklatıldı',
  merging: 'Birleştiriliyor',
  completed: 'Tamamlandı',
  failed: 'Hata',
  cancelled: 'İptal edildi',
};

/** Statuses that need fast polling (work is happening or about to). */
export const ACTIVE_STATUSES = new Set(['queued', 'probing', 'downloading', 'merging']);
/** Statuses shown under the "Etkin" filter (unfinished, including paused). */
export const UNFINISHED_STATUSES = new Set([...ACTIVE_STATUSES, 'paused']);
export const FAILED_STATUSES = new Set(['failed', 'cancelled']);

export const CATEGORIES = [
  { id: 'all', label: 'Tümü' },
  { id: 'video', label: 'Video' },
  { id: 'audio', label: 'Ses' },
  { id: 'document', label: 'Belge' },
  { id: 'archive', label: 'Arşiv' },
  { id: 'program', label: 'Program' },
  { id: 'image', label: 'Resim' },
  { id: 'other', label: 'Diğer' },
];
const CATEGORY_IDS = new Set(CATEGORIES.map(c => c.id));

export const STATUS_FILTERS = [
  { id: 'all', label: 'Tümü' },
  { id: 'active', label: 'Etkin' },
  { id: 'queued', label: 'Kuyrukta' },
  { id: 'completed', label: 'Tamamlanan' },
  { id: 'failed', label: 'Hatalı' },
];

export const SOURCE_LABELS = { app: '', extension: 'Uzantı', capture: 'Yakalandı' };

export function categoryOf(record) {
  const category = record?.category;
  return category && CATEGORY_IDS.has(category) && category !== 'all' ? category : 'other';
}

export function isActive(record) {
  return ACTIVE_STATUSES.has(record?.status);
}

/** Waiting in the user's queue ("Kuyruğa ekle") or for a free download slot. */
export function isQueued(record) {
  return record?.in_queue === true || record?.status === 'queued';
}

/** Pill text: paused records that sit in the queue read "Kuyrukta". */
export function statusLabel(record) {
  if (record?.in_queue === true && (record.status === 'paused' || record.status === 'queued')) return 'Kuyrukta';
  return STATUS_LABELS[record?.status] || String(record?.status || '');
}

export function matchesStatus(record, filter) {
  switch (filter) {
    case 'active': return UNFINISHED_STATUSES.has(record.status);
    case 'queued': return isQueued(record) && UNFINISHED_STATUSES.has(record.status);
    case 'completed': return record.status === 'completed';
    case 'failed': return FAILED_STATUSES.has(record.status);
    default: return true;
  }
}

export function displayName(record) {
  if (record?.filename) return String(record.filename);
  try {
    const url = new URL(record.url);
    const last = decodeURIComponent(url.pathname.split('/').filter(Boolean).pop() || '');
    return last || url.hostname;
  } catch {
    return String(record?.url || 'İndirme');
  }
}

export function matchesQuery(record, query) {
  const needle = String(query || '').trim().toLocaleLowerCase('tr');
  if (!needle) return true;
  const haystack = `${displayName(record)} ${record.url || ''} ${record.page_url || ''}`.toLocaleLowerCase('tr');
  return haystack.includes(needle);
}

/** Apply category + status + text filters. Preserves list order. */
export function filterDownloads(list, { category = 'all', status = 'all', query = '' } = {}) {
  return (list || []).filter(record =>
    (category === 'all' || categoryOf(record) === category) &&
    matchesStatus(record, status) &&
    matchesQuery(record, query));
}

/** Sections of the list, top to bottom: what is stopped stands below the queue and above what is done. */
export const SECTIONS = [
  { id: 'active', label: 'İndiriliyor', actions: ['pause', 'cancel'] },
  { id: 'queued', label: 'Sırada', actions: ['pause', 'cancel'] },
  { id: 'paused', label: 'Duraklatıldı', actions: ['resume', 'cancel'] },
  { id: 'failed', label: 'Hata verenler', actions: ['retry', 'remove'] },
  { id: 'completed', label: 'İndirilenler', actions: ['remove'] },
  { id: 'cancelled', label: 'İptal edilenler', actions: ['retry', 'remove'] },
];

export function sectionOf(record) {
  const status = record?.status;
  if (status === 'probing' || status === 'downloading' || status === 'merging') return 'active';
  if (status === 'queued' || (status === 'paused' && record.in_queue)) return 'queued';
  return SECTIONS.some(section => section.id === status) ? status : 'completed';
}

/** Records grouped for the list; the order inside a section is kept, the queue runs first-to-last. */
export function arrange(records) {
  const parts = SECTIONS.map(section => ({ ...section, records: [] }));
  for (const record of records) parts.find(part => part.id === sectionOf(record)).records.push(record);
  parts.find(part => part.id === 'queued').records.reverse();
  const position = record => Number(record.queue_position) || Infinity;
  parts.find(part => part.id === 'queued').records.sort((a, b) => (position(a) === position(b) ? 0 : position(a) - position(b)));
  return parts.filter(part => part.records.length);
}

/** Ids an action can be used on. */
export function actionable(records, action) {
  const allowed = {
    pause: record => (ACTIVE_STATUSES.has(record.status) && record.status !== 'merging')
      || (record.status === 'paused' && record.in_queue),
    resume: record => record.status === 'paused' && !record.awaiting_folder,
    cancel: record => UNFINISHED_STATUSES.has(record.status),
    retry: record => FAILED_STATUSES.has(record.status),
    remove: () => true,
  }[action];
  return allowed ? records.filter(allowed).map(record => record.id) : [];
}

/** Count per category id (incl. "all"), for chip badges. */
export function countByCategory(list) {
  const counts = Object.fromEntries(CATEGORIES.map(c => [c.id, 0]));
  for (const record of list || []) {
    counts.all += 1;
    counts[categoryOf(record)] += 1;
  }
  return counts;
}

/** Footer/badge numbers. */
export function summarize(list) {
  let active = 0;
  let speed = 0;
  let finished = 0;
  for (const record of list || []) {
    if (isActive(record)) active += 1;
    if (record.status === 'downloading' || record.status === 'merging') speed += Math.max(0, Number(record.speed_bps) || 0);
    if (record.status === 'completed' || record.status === 'cancelled') finished += 1;
  }
  return { active, speed, finished, total: (list || []).length };
}

export function pollInterval(list) {
  return (list || []).some(isActive) ? 1000 : 4000;
}

/** Overall percent 0..100, or null when the size is unknown. */
export function progressPercent(record) {
  if (record?.status === 'completed') return 100;
  const total = Number(record?.total_bytes);
  const done = Number(record?.downloaded_bytes) || 0;
  if (!Number.isFinite(total) || total <= 0) return null;
  return Math.min(100, Math.max(0, (done / total) * 100));
}

/**
 * IDM-style segment layout. Each segment covers [start, end] (inclusive) bytes and has
 * `done` bytes written from its start. Returns percentages of the whole file:
 * [{left, width, done}] where done is 0..1 of that segment.
 */
export function segmentLayout(segments, totalBytes) {
  const valid = (Array.isArray(segments) ? segments : [])
    .map(s => ({ start: Number(s?.start), end: Number(s?.end), done: Number(s?.done) || 0 }))
    .filter(s => Number.isFinite(s.start) && Number.isFinite(s.end) && s.end >= s.start)
    .sort((a, b) => a.start - b.start)
    .slice(0, 32);
  if (!valid.length) return [];
  let total = Number(totalBytes);
  const maxEnd = valid[valid.length - 1].end + 1;
  if (!Number.isFinite(total) || total <= 0) total = maxEnd;
  total = Math.max(total, maxEnd);
  return valid.map(s => {
    const span = s.end - s.start + 1;
    return {
      left: (s.start / total) * 100,
      width: (span / total) * 100,
      done: Math.min(1, Math.max(0, s.done / span)),
    };
  });
}

/**
 * The bar is drawn as a full-width gradient with "remaining" covers on top, so the
 * gradient stays continuous across segments. Returns covers + divider positions (%).
 */
export function segmentCovers(record) {
  const layout = segmentLayout(record?.segments, record?.total_bytes);
  if (record?.status === 'completed') return { covers: [], dividers: [], mode: 'complete' };
  if (layout.length) {
    const covers = [];
    for (const seg of layout) {
      const width = seg.width * (1 - seg.done);
      if (width > 0.05) covers.push({ left: seg.left + seg.width * seg.done, width });
    }
    // Gaps between segments (bytes not assigned to any worker) are still missing.
    let cursor = 0;
    for (const seg of layout) {
      if (seg.left - cursor > 0.05) covers.push({ left: cursor, width: seg.left - cursor });
      cursor = Math.max(cursor, seg.left + seg.width);
    }
    if (100 - cursor > 0.05) covers.push({ left: cursor, width: 100 - cursor });
    const dividers = layout.length > 1 ? layout.slice(1).map(seg => seg.left) : [];
    return { covers, dividers, mode: 'segments' };
  }
  const percent = progressPercent(record);
  if (percent === null) return { covers: [], dividers: [], mode: 'indeterminate' };
  return { covers: percent < 100 ? [{ left: percent, width: 100 - percent }] : [], dividers: [], mode: 'single' };
}

const CODEC_NAMES = [
  [/^avc|^h264/i, 'H.264'],
  [/^(hev|hvc|h265)/i, 'H.265'],
  [/^vp0?9/i, 'VP9'],
  [/^vp0?8/i, 'VP8'],
  [/^av0?1/i, 'AV1'],
  [/^mp4a|^aac/i, 'AAC'],
  [/^opus/i, 'Opus'],
  [/^vorbis/i, 'Vorbis'],
  [/^mp3/i, 'MP3'],
  [/^flac/i, 'FLAC'],
];

export function codecName(codec) {
  if (!codec || codec === 'none') return '';
  for (const [pattern, name] of CODEC_NAMES) if (pattern.test(codec)) return name;
  return String(codec).split('.')[0].toUpperCase();
}

/** Well-known names for common heights (UI and extension use the same labels). */
const HEIGHT_NAMES = { 4320: '8K', 2160: '4K', 1440: '2K', 1080: 'Full HD', 720: 'HD' };

/** 2160 → "2160p · 4K"; 1080 + 60 fps → "1080p60 · Full HD"; 480 → "480p". */
export function heightLabel(height, fps = 0) {
  const value = Math.round(Number(height) || 0);
  if (value <= 0) return '';
  const rate = Math.round(Number(fps) || 0);
  const base = `${value}p${rate >= 50 ? rate : ''}`;
  return HEIGHT_NAMES[value] ? `${base} · ${HEIGHT_NAMES[value]}` : base;
}

/** The audio stream yt-dlp's "best" would most likely take: highest bitrate, then size. */
export function bestAudio(probe) {
  const items = (probe?.audio || []).filter(item => item && item.id !== null && item.id !== undefined);
  if (!items.length) return null;
  return [...items].sort((a, b) =>
    (Number(b.abr) || 0) - (Number(a.abr) || 0) || (Number(b.filesize) || 0) - (Number(a.filesize) || 0))[0];
}

/** "Opus · 160 kb/sn · ~61 MB" for the single "En iyi ses" card ('' when nothing is known). */
export function bestAudioDetail(probe) {
  const audio = bestAudio(probe);
  if (!audio) return '';
  const abr = Math.round(Number(audio.abr) || 0);
  return [
    codecName(audio.codec) || String(audio.ext || '').toUpperCase(),
    abr ? `${abr} kb/sn` : '',
    Number(audio.filesize) > 0 ? `~${formatBytes(audio.filesize)}` : '',
  ].filter(Boolean).join(' · ');
}

/** "1080p" is the shorter side: 1920×1080 and the vertical 1080×1920 are the same quality. */
export function qualityOf(item) {
  const height = Math.round(Number(item?.height) || 0);
  const width = Math.round(Number(item?.width) || 0);
  return width > 0 && height > 0 ? Math.min(width, height) : height;
}

/**
 * Video quality choices from a probe catalog: one row per unique height, best first,
 * preceded by "En iyi (<top label>)". Each option: {key, label, detail, size, height, format_id}.
 * `size` estimates the biggest video stream of that height + the best audio stream.
 * The server picks streams by height, so format_id stays empty.
 */
export function videoQualityOptions(probe) {
  const groups = new Map();
  for (const item of probe?.video || []) {
    const height = qualityOf(item);
    if (!item || height <= 0 || height > 8640) continue;
    const group = groups.get(height) || { height, fps: 0, width: 0, tall: 0, size: 0, codecs: [] };
    group.fps = Math.max(group.fps, Math.round(Number(item.fps) || 0));
    group.width = Math.max(group.width, Math.round(Number(item.width) || 0));
    group.tall = Math.max(group.tall, Math.round(Number(item.height) || 0));
    group.size = Math.max(group.size, Number(item.filesize) || 0);
    const codec = codecName(item.codec);
    if (codec && !group.codecs.includes(codec)) group.codecs.push(codec);
    groups.set(height, group);
  }
  const audioSize = Number(bestAudio(probe)?.filesize) || 0;
  const rows = [...groups.values()].sort((a, b) => b.height - a.height).map(group => ({
    key: `h:${group.height}`,
    label: heightLabel(group.height, group.fps),
    detail: [
      group.width ? `${group.width}×${group.tall}` : '',
      group.fps ? `${group.fps} fps` : '',
      group.codecs.join(', '),
    ].filter(Boolean).join(' · '),
    size: group.size > 0 ? `~${formatBytes(group.size + audioSize)}` : '',
    height: group.height,
    format_id: '',
  }));
  const top = rows[0];
  const best = {
    key: 'best',
    label: top ? `En iyi (${top.label})` : 'En iyi kalite',
    detail: top ? 'Önerilen · kaynak değişirse yine en iyisi seçilir' : 'Otomatik',
    size: top?.size || '',
    height: 0,
    format_id: '',
  };
  return [best, ...rows];
}

/** Pick the default quality key: matching height from settings, else the nearest lower, else best. */
export function defaultQualityKey(options, preferredHeight) {
  const height = Number(preferredHeight) || 0;
  if (height > 0) {
    const match = options.find(option => option.height === height) ||
      options.find(option => option.height > 0 && option.height <= height);
    if (match) return match.key;
  }
  return options[0]?.key ?? 'best';
}

/** Cheap signature of what a list row shows, to skip no-op DOM updates. */
export function rowSignature(record) {
  return JSON.stringify([
    record.status, record.filename, record.downloaded_bytes, record.total_bytes, record.speed_bps,
    record.eta_seconds, record.connections, record.active_connections, record.segments,
    record.error, record.message, record.saved_path, record.category, record.source,
    record.in_queue, record.queue_position, record.route_label, record.fragments, record.average_speed_bps,
    record.elapsed_seconds, record.checksum, record.scan, record.speed_limit_kbps,
    record.awaiting_folder, record.extra_files, record.group, record.target_dir,
  ]);
}

/** Row-menu actions grouped (the view draws separators between groups). */
export function menuGroups(record) {
  const status = record.status;
  const unfinished = UNFINISHED_STATUSES.has(status);
  const state = [];
  if (status === 'downloading' || status === 'queued' || status === 'probing') state.push('pause');
  if (status === 'paused' && record.awaiting_folder) state.push('folder');
  if (status === 'paused') state.push('resume');
  const list = record.group?.id ? ['list-pause', 'list-resume', 'list-cancel'] : [];
  if (FAILED_STATUSES.has(status)) state.push('retry');
  if (status !== 'cancelled') state.push('window');
  const file = [];
  if (status === 'completed') file.push('open', 'reveal');
  if (status !== 'merging') file.push('rename');
  if (['paused', 'failed', 'queued'].includes(status) && !record.awaiting_folder) file.push('folder');
  if (status === 'completed') file.push('checksum');
  const queue = [];
  if (unfinished && isQueued(record)) queue.push('move-top', 'move-up', 'move-down', 'move-bottom');
  const tools = [];
  if (unfinished && status !== 'merging') tools.push('limit');
  if (status === 'failed' || (status === 'paused' && record.resumable !== false && record.kind === 'file')) tools.push('refresh');
  tools.push('copy');
  const end = [];
  if (unfinished) end.push('cancel');
  end.push('remove');
  return [state, list, file, queue, tools, end].filter(group => group.length);
}

/** Flat list of every action the row menu offers. */
export function availableActions(record) {
  return menuGroups(record).flat();
}

/** "Kuyrukta #3" for queued records with a known position, else ''. */
export function queueBadge(record) {
  if (!isQueued(record) || !UNFINISHED_STATUSES.has(record.status)) return '';
  const position = Math.round(Number(record.queue_position) || 0);
  return position > 0 ? `Kuyrukta #${position}` : 'Kuyrukta';
}

/** yt-dlp fragment progress → "Parça 12/340" ('' when unknown). */
export function fragmentText(record) {
  const done = Math.max(0, Math.round(Number(record?.fragments?.done) || 0));
  const total = Math.round(Number(record?.fragments?.total) || 0);
  if (total <= 0 || record?.status === 'completed') return '';
  return `Parça ${Math.min(done, total)}/${total}`;
}

const ALGO_LABELS = { md5: 'MD5', sha1: 'SHA-1', sha256: 'SHA-256' };
export const CHECKSUM_ALGOS = Object.entries(ALGO_LABELS).map(([id, label]) => ({ id, label }));
export const algoLabel = algo => ALGO_LABELS[algo] || String(algo || '').toUpperCase();

/** Small badges for the row title: checksum + virus scan. [{key, text, tone, title}] */
export function recordBadges(record) {
  const badges = [];
  const checksum = record?.checksum;
  if (checksum && checksum.status) {
    const name = algoLabel(checksum.algo);
    if (checksum.status === 'running') badges.push({ key: 'checksum', text: `${name} hesaplanıyor…`, tone: 'muted', title: 'Sağlama değeri hesaplanıyor' });
    else if (checksum.status === 'done' && checksum.value) badges.push({ key: 'checksum', text: `${name} ✓`, tone: 'accent', title: `${name}: ${checksum.value}` });
    else if (checksum.status === 'error') badges.push({ key: 'checksum', text: `${name} hatası`, tone: 'danger', title: 'Sağlama değeri hesaplanamadı' });
  }
  const scan = record?.scan;
  if (scan && scan.status) {
    const detail = scan.detail ? `: ${scan.detail}` : '';
    if (scan.status === 'running') badges.push({ key: 'scan', text: 'Taranıyor…', tone: 'muted', title: 'ClamAV ile taranıyor' });
    else if (scan.status === 'clean') badges.push({ key: 'scan', text: 'Temiz', tone: 'success', title: `ClamAV: tehdit bulunmadı${detail}` });
    else if (scan.status === 'infected') badges.push({ key: 'scan', text: 'Virüs bulundu', tone: 'danger', title: `ClamAV uyarısı${detail}` });
    else if (scan.status === 'error') badges.push({ key: 'scan', text: 'Taranamadı', tone: 'warning', title: `Virüs taraması yapılamadı${detail}` });
  }
  return badges;
}

/** Footer line from GET /api/stats → "Bugün 3,2 GB · Toplam 41 GB" ('' when unavailable). */
export function statsText(stats) {
  if (!stats || typeof stats !== 'object') return '';
  const today = Number(stats.today_bytes);
  const total = Number(stats.total_bytes);
  if (!Number.isFinite(today) && !Number.isFinite(total)) return '';
  return [
    Number.isFinite(today) ? `Bugün ${formatBytes(today)}` : '',
    Number.isFinite(total) ? `Toplam ${formatBytes(total)}` : '',
  ].filter(Boolean).join(' · ');
}

/** Rows for the Settings "İstatistik" panel: [{key, label, value}] ([] when unavailable). */
export function statsRows(stats) {
  if (!stats || typeof stats !== 'object') return [];
  const bytes = key => (Number.isFinite(Number(stats[key])) && stats[key] !== null ? formatBytes(Number(stats[key])) : '—');
  const count = Number(stats.completed_count);
  const speed = Number(stats.average_speed_bps);
  return [
    { key: 'today', label: 'Bugün', value: bytes('today_bytes') },
    { key: 'week', label: 'Bu hafta', value: bytes('week_bytes') },
    { key: 'total', label: 'Toplam', value: bytes('total_bytes') },
    { key: 'count', label: 'Tamamlanan', value: Number.isFinite(count) && stats.completed_count !== null ? `${Math.round(count).toLocaleString('tr-TR')} dosya` : '—' },
    { key: 'speed', label: 'Ortalama hız', value: speed > 0 ? formatSpeed(speed) : '—' },
  ];
}

/** Longer tooltip for the stats line. */
export function statsTitle(stats) {
  if (!stats || typeof stats !== 'object') return '';
  const parts = [];
  if (Number.isFinite(Number(stats.week_bytes))) parts.push(`Bu hafta ${formatBytes(stats.week_bytes)}`);
  if (Number.isFinite(Number(stats.completed_count))) parts.push(`${Math.round(Number(stats.completed_count))} tamamlanan dosya`);
  if (Number(stats.average_speed_bps) > 0) parts.push(`ortalama ${formatBytes(stats.average_speed_bps)}/sn`);
  return parts.join(' · ');
}

/** Unique http(s) URLs from dropped / pasted text (text/uri-list or plain), in order. */
export function urlsFromText(text, limit = 1000) {
  const seen = new Set();
  for (const raw of String(text || '').split(/[\s<>"']+/)) {
    if (!raw || raw.startsWith('#')) continue;
    const url = normalizeUrl(raw.replace(/[),.;]+$/, ''));
    if (url && !seen.has(url)) {
      seen.add(url);
      if (seen.size >= limit) break;
    }
  }
  return [...seen];
}

const EXTENSION_CATEGORIES = {
  video: ['mp4', 'mkv', 'webm', 'mov', 'avi', 'm4v', 'wmv', 'flv', 'mpg', 'mpeg', '3gp', 'ts', 'm2ts'],
  audio: ['mp3', 'm4a', 'aac', 'flac', 'wav', 'ogg', 'opus', 'wma', 'aiff', 'aif', 'm4b', 'mka'],
  document: ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'odt', 'ods', 'odp', 'txt', 'rtf', 'epub', 'csv', 'md'],
  archive: ['zip', 'rar', '7z', 'tar', 'gz', 'tgz', 'bz2', 'xz', 'zst', 'iso'],
  program: ['exe', 'msi', 'deb', 'rpm', 'appimage', 'dmg', 'pkg', 'apk', 'flatpak', 'snap', 'sh', 'bin', 'jar'],
  image: ['jpg', 'jpeg', 'png', 'gif', 'webp', 'svg', 'bmp', 'tif', 'tiff', 'heic', 'avif', 'ico'],
};
const EXTENSION_LOOKUP = new Map(
  Object.entries(EXTENSION_CATEGORIES).flatMap(([category, list]) => list.map(ext => [ext, category])));

/** Guess a category from a file name ("film.MKV" → "video"). */
export function categoryFromName(name) {
  const match = /\.([a-z0-9]{1,10})$/i.exec(String(name || '').trim());
  return (match && EXTENSION_LOOKUP.get(match[1].toLowerCase())) || 'other';
}

/** Accept only http(s) URLs without embedded credentials. Returns normalized href or null. */
export function normalizeUrl(text) {
  try {
    const url = new URL(String(text || '').trim());
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

/** Compare a pasted checksum with the computed one → 'match' | 'mismatch' | '' (empty input). */
export function compareChecksum(expected, actual) {
  const clean = value => String(value || '').trim().toLowerCase().replace(/^(md5|sha-?1|sha-?256)[:\s]+/, '').replace(/[\s:-]/g, '');
  const want = clean(expected);
  if (!want) return '';
  return want === clean(actual) ? 'match' : 'mismatch';
}
