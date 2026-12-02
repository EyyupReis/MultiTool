/*
 * Media source discovery helpers (pure). Candidates come from three places:
 * the page DOM (<video>/<audio>/<source>), performance resource entries
 * (both reported by content.js) and webRequest responses observed per tab.
 */

import {httpUrl, urlFilename} from './core.js';

const MANIFEST_MIME = new Set([
  'application/vnd.apple.mpegurl',
  'application/x-mpegurl',
  'audio/mpegurl',
  'audio/x-mpegurl',
  'application/dash+xml',
  'video/vnd.mpeg.dash.mpd',
]);
const MEDIA_EXT = /\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|m4a|mp3|aac|wav|ogg|oga|opus|flac)$/i;
const SEGMENT_EXT = /\.(m4s|ts|cmfv|cmfa|aac-\d+)$/i;

/**
 * Sites whose *page* URL yt-dlp handles best (direct stream URLs there are
 * short-lived, range-limited or signed). Used for ranking and for the
 * "page" context menu entry.
 */
export const YTDLP_SITES = Object.freeze([
  'youtube.com',
  'youtu.be',
  'vimeo.com',
  'dailymotion.com',
  'twitch.tv',
  'twitter.com',
  'x.com',
  'facebook.com',
  'instagram.com',
  'tiktok.com',
  'soundcloud.com',
  'bilibili.com',
  'reddit.com',
  'streamable.com',
  'bandcamp.com',
  'mixcloud.com',
  'ted.com',
  'rumble.com',
  'kick.com',
]);

/** Match patterns for contextMenus documentUrlPatterns. */
export const YTDLP_PAGE_PATTERNS = Object.freeze(
  YTDLP_SITES.flatMap((site) => [`https://${site}/*`, `https://*.${site}/*`]),
);

function mimeType(mime) {
  return String(mime || '').toLowerCase().split(';')[0].trim();
}

function pathname(url) {
  try {
    return new URL(url).pathname;
  } catch {
    return '';
  }
}

export function isYtdlpSite(pageUrl) {
  let host;
  try {
    host = new URL(pageUrl).hostname.toLowerCase();
  } catch {
    return false;
  }
  return YTDLP_SITES.some((site) => host === site || host.endsWith(`.${site}`));
}

/** "hls" | "dash" | "file" | null — null when the URL is not a usable media source. */
export function streamType(url, mime = '') {
  if (!httpUrl(url)) return null;
  const path = pathname(url);
  const type = mimeType(mime);
  if (SEGMENT_EXT.test(path) || type === 'video/mp2t' || type === 'video/iso.segment') return null;
  if (/\.m3u8$/i.test(path) || (MANIFEST_MIME.has(type) && type.includes('mpegurl'))) return 'hls';
  if (/\.mpd$/i.test(path) || type === 'application/dash+xml' || type === 'video/vnd.mpeg.dash.mpd') {
    return 'dash';
  }
  if (type.startsWith('video/') || type.startsWith('audio/') || type === 'application/ogg') return 'file';
  if (MEDIA_EXT.test(path)) return 'file';
  return null;
}

export function isMediaResponse(url, mime = '') {
  return streamType(url, mime) !== null;
}

export function candidateLabel(candidate) {
  if (candidate.origin === 'page') return 'Sayfa adresi';
  const type = candidate.type || streamType(candidate.url, candidate.mime) || 'file';
  let host = '';
  try {
    host = new URL(candidate.url).hostname.replace(/^www\./, '');
  } catch {
    /* ignore */
  }
  const name = urlFilename(candidate.url).slice(-40);
  const prefix =
    type === 'hls' ? 'HLS akışı' : type === 'dash' ? 'DASH akışı' : candidate.origin === 'dom' ? 'Medya öğesi' : 'Ağ kaynağı';
  return [prefix, host, name].filter(Boolean).join(' · ');
}

/** Merge candidate lists, de-duplicating by URL; keeps the newest `limit`. */
export function mergeCandidates(previous = [], incoming = [], limit = 40) {
  const result = new Map();
  for (const candidate of [...previous, ...incoming]) {
    const url = httpUrl(candidate?.url);
    if (!url) continue;
    const mime = String(candidate.mime || '').slice(0, 120);
    const existing = result.get(url);
    if (existing) {
      if (!existing.mime && mime) existing.mime = mime;
      continue;
    }
    const type = streamType(url, mime);
    if (!type && candidate.origin !== 'dom') continue;
    result.set(url, {url, mime, type: type || 'file', origin: candidate.origin === 'dom' ? 'dom' : 'network'});
  }
  return [...result.values()].slice(-limit);
}

/**
 * Ordered candidate list for the overlay picker / context menus.
 *  - yt-dlp sites: page URL first, then the element's own http sources.
 *  - elsewhere: element sources, stream manifests, other network media,
 *    then the page URL as a last resort (yt-dlp generic extractor).
 */
export function rankCandidates({pageUrl, dom = [], network = [], limit = 20}) {
  const page = httpUrl(pageUrl);
  const domList = mergeCandidates([], dom.map((item) => ({...item, origin: 'dom'})));
  const netList = mergeCandidates([], network.map((item) => ({...item, origin: 'network'})));
  const pageCandidate = page ? [{url: page, mime: '', type: 'page', origin: 'page'}] : [];

  let ordered;
  if (page && isYtdlpSite(page)) {
    ordered = [...pageCandidate, ...domList];
  } else {
    const manifests = netList.filter((item) => item.type === 'hls' || item.type === 'dash');
    const files = netList.filter((item) => item.type === 'file');
    ordered = [...domList, ...manifests, ...files.reverse(), ...pageCandidate];
  }

  const seen = new Set();
  const unique = [];
  for (const candidate of ordered) {
    if (seen.has(candidate.url)) continue;
    seen.add(candidate.url);
    unique.push({...candidate, label: candidateLabel(candidate)});
  }
  return unique.slice(0, limit);
}

/** URL to act on for a context menu click (handles blob: media). */
export function pickMenuUrl(info, ranked = []) {
  const link = httpUrl(info?.linkUrl);
  if (link) return link;
  const src = httpUrl(info?.srcUrl);
  if (src && !isYtdlpSite(info?.pageUrl)) return src;
  if (ranked.length) return ranked[0].url;
  return src || httpUrl(info?.pageUrl) || httpUrl(info?.frameUrl);
}
