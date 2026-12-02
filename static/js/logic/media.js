// Pure helpers for page videos, playlists / channels, outputs and the save folder (v3.2).
// DOM-free so node tests can import them.

import { formatDuration } from '../format.js';

const YOUTUBE = /(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$/i;
const CHANNEL_PATH = /^\/(@[^/]+|channel\/[^/]+|c\/[^/]+|user\/[^/]+)(\/(videos|shorts|streams|live|featured|playlists|releases|podcasts))?\/?$/;

function parse(url) {
  try { return new URL(url); } catch { return null; }
}

/** 'playlist' | 'channel' | null — same rules as app/downloads/ytinfo.list_kind. */
export function listKind(url) {
  const parsed = parse(url);
  if (!parsed || !YOUTUBE.test(parsed.hostname)) return null;
  if (parsed.pathname.replace(/\/$/, '') === '/playlist' && parsed.searchParams.get('list')) return 'playlist';
  if (CHANNEL_PATH.test(parsed.pathname)) return 'channel';
  return null;
}

/** Playlist URL of a watch URL with list= (endless "RD" mixes excluded), else null. */
export function playlistOf(url) {
  const parsed = parse(url);
  if (!parsed || !YOUTUBE.test(parsed.hostname)) return null;
  const list = parsed.searchParams.get('list') || '';
  if (!/^[A-Za-z0-9_-]{2,64}$/.test(list) || list.startsWith('RD')) return null;
  return `https://www.youtube.com/playlist?list=${list}`;
}

export const LIST_KIND_LABELS = { playlist: 'Oynatma listesi', channel: 'Kanal', playlists: 'Kanalın oynatma listeleri' };
export const CHANNEL_TABS = [
  { id: 'all', label: 'Tümü' },
  { id: 'videos', label: 'Videolar' },
  { id: 'shorts', label: 'Shorts' },
  { id: 'playlists', label: 'Oynatma listeleri' },
];

/** The channel tab a pasted channel link points to ('all' for the channel itself). */
export function channelTab(url) {
  const tab = CHANNEL_PATH.exec(parse(url)?.pathname || '')?.[3] || '';
  if (['playlists', 'releases', 'podcasts'].includes(tab)) return 'playlists';
  return ['videos', 'shorts'].includes(tab) ? tab : 'all';
}

/** "~/İndirilenler" style label of a folder path; '' → the default folder label. */
export function folderLabel(path, home = '') {
  const text = String(path || '').trim();
  if (!text) return 'Varsayılan indirme klasörü';
  if (home && (text === home || text.startsWith(`${home}/`))) return `~${text.slice(home.length)}`;
  return text;
}

/** Home folder guessed from the default download folder ("/home/u/Downloads" → "/home/u"). */
export function homeOf(folder) {
  const match = /^(\/home\/[^/]+|\/Users\/[^/]+|[A-Za-z]:\\Users\\[^\\]+)/.exec(String(folder || ''));
  return match ? match[1] : '';
}

/** The folder a new download dialog starts with. */
export function initialFolder(settings, health) {
  const download = settings?.download || {};
  return download.last_folder || download.folder || health?.download_folder || '';
}

/** Caption hint for the transcript option. */
export function captionNote(probe, whisperFallback) {
  if (!probe || probe.direct) return '';
  const captions = probe.captions;
  if (probe.has_captions && captions) {
    const kind = captions.automatic ? 'otomatik altyazı' : 'altyazı';
    return `Kaynakta ${kind} var (${captions.language}); saniyeler içinde .srt ve .txt olarak kaydedilir.`;
  }
  return whisperFallback
    ? 'Kaynakta altyazı yok: ses Whisper ile bu bilgisayarda yazıya dökülür (Transkriptler).'
    : 'Kaynakta altyazı yok. “Altyazı yoksa Whisper” açıkken ses yazıya dökülür.';
}

/** media object for POST /api/downloads from the dialog choices. */
export function mediaChoice({ kind = 'video', videoFormat = 'mp4', height = 0, transcript = false,
  alsoAudio = false, whisper = false } = {}) {
  if (kind === 'transcript') {
    return { kind: 'transcript', audio_format: 'auto', video_format: 'auto', video_height: 0, format_id: '',
      subtitles: true, also_audio: false, whisper_fallback: Boolean(whisper) };
  }
  if (kind === 'audio') {
    return { kind: 'audio', audio_format: 'auto', video_format: 'auto', video_height: 0, format_id: '',
      subtitles: Boolean(transcript), also_audio: false, whisper_fallback: Boolean(transcript && whisper) };
  }
  return { kind: 'video', audio_format: 'auto', video_format: videoFormat || 'auto',
    video_height: Math.max(0, Math.min(8640, Math.round(Number(height) || 0))), format_id: '',
    subtitles: Boolean(transcript), also_audio: Boolean(alsoAudio), whisper_fallback: Boolean(transcript && whisper) };
}

/** Case-insensitive (tr) title filter for list entries. */
export function filterEntries(entries, query) {
  const needle = String(query || '').trim().toLocaleLowerCase('tr-TR');
  if (!needle) return entries;
  return entries.filter(entry => String(entry.title || '').toLocaleLowerCase('tr-TR').includes(needle));
}

/** "12 / 340 video seçili · toplam 3 sa 20 dk" */
export function selectionSummary(entries, selected, noun = 'video') {
  const chosen = entries.filter(entry => selected.has(entry.url));
  const seconds = chosen.reduce((sum, entry) => sum + (Number(entry.duration) || 0), 0);
  const duration = seconds > 0 ? ` · toplam ${formatDuration(seconds)}` : '';
  return `${chosen.length} / ${entries.length} ${noun} seçili${duration}`;
}

/** What a collection will save, as a short sentence; '' when nothing is chosen. */
export function outputsSummary({ video, audio, transcript, height = 0 }) {
  const parts = [];
  if (video) parts.push(height ? `${height}p video` : 'en iyi kalitede video');
  if (audio) parts.push(video ? 'ayrı ses dosyası' : 'en iyi ses');
  if (transcript) parts.push('transkript (.srt + .txt)');
  if (!parts.length) return '';
  const last = parts.pop();
  return `Her video için ${parts.length ? `${parts.join(', ')} ve ${last}` : last} kaydedilir.`;
}

/** Body for POST /api/downloads/collection. */
export function collectionBody({ entries, selected, title, targetDir, subfolder = true, numbered = true,
  video = true, audio = false, transcript = false, whisper = false, height = 0, videoFormat = 'mp4',
  start = true }) {
  const items = [];
  entries.forEach((entry, index) => {
    if (selected.has(entry.url)) items.push({ url: entry.url, title: entry.title || '', index: index + 1,
      ...(Number(entry.duration) > 0 ? { duration: Number(entry.duration) } : {}), ...(entry.short ? { short: true } : {}) });
  });
  return {
    items, title: title || 'Liste', target_dir: targetDir || '', subfolder, numbered,
    video, audio, transcript, whisper_fallback: Boolean(transcript && whisper),
    video_height: Math.max(0, Math.round(Number(height) || 0)), video_format: videoFormat || 'mp4', start,
  };
}

/** "Liste: Benim listem · 3/20" for a record that belongs to a playlist / channel. */
export function groupText(record) {
  const group = record?.group;
  if (!group || !group.title) return '';
  return group.total ? `${group.title} · ${group.index}/${group.total}` : group.title;
}

/** Extra files of a finished page video → short labels ("SRT", "TXT", "M4A"). */
export function extraLabels(record) {
  return (record?.extra_files || []).map(file => {
    const name = String(file?.name || '');
    const ext = /\.([^.]+)$/.exec(name)?.[1] || '';
    return { label: ext.toUpperCase(), name, path: file?.path || '' };
  }).filter(item => item.label);
}

/** Seconds counter for long waits ("Bağlantı inceleniyor… 3 sn"). */
export function waitingText(base, startedAt, now = Date.now()) {
  const seconds = Math.max(0, Math.floor((now - startedAt) / 1000));
  return seconds >= 1 ? `${base} ${seconds} sn` : base;
}
