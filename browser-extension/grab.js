/*
 * Page link grabber ("Sayfadaki tüm bağlantıları indir", IDM's "Download all
 * links"). The service worker collects links from every frame of a tab with
 * chrome.scripting.executeScript, stores them in chrome.storage.session and
 * opens grabber.html, which filters them and sends the selection to
 * POST /api/downloads/bulk.
 */

import {cookieHeader, fileExtension, hostFamily, httpUrl, urlFilename} from './core.js';

export const GRAB_KEY_PREFIX = 'mtGrab:';
const GRAB_IDS_KEY = 'mtGrabIds';
export const MAX_LINKS = 5000;
export const BULK_CHUNK = 500;

/** Category order and Turkish group titles (same categories as the app). */
export const LINK_CATEGORIES = Object.freeze([
  {id: 'video', label: 'Video'},
  {id: 'audio', label: 'Ses'},
  {id: 'document', label: 'Belge'},
  {id: 'archive', label: 'Arşiv'},
  {id: 'program', label: 'Program'},
  {id: 'image', label: 'Resim'},
  {id: 'other', label: 'Diğer'},
]);

// Kept in sync with app/downloads/categories.py (+ stream manifests as video).
const EXTENSIONS = {
  video: 'mp4 mkv webm mov avi m4v wmv flv mpg mpeg 3gp ts m2ts ogv vob m3u8 mpd',
  audio: 'mp3 m4a aac flac wav ogg oga opus wma aiff aif alac mka weba m4b ac3',
  document: 'pdf doc docx odt rtf txt md xls xlsx ods csv ppt pptx odp epub mobi djvu tex',
  archive: 'zip rar 7z tar gz tgz bz2 tbz2 xz txz zst lz lzma cab iso img dmg',
  program: 'exe msi msix appx apk deb rpm appimage flatpak snap pkg sh bat cmd jar',
  image: 'jpg jpeg png gif webp bmp svg tif tiff heic avif ico raw psd',
};
const CATEGORY_OF_EXTENSION = new Map(
  Object.entries(EXTENSIONS).flatMap(([category, list]) => list.split(' ').map((ext) => [ext, category])),
);

/** Lower-case extension of a URL's last path segment ("" when none). */
export function linkExtension(url) {
  const name = urlFilename(url);
  const extension = fileExtension(name);
  return extension.length <= 12 ? extension : '';
}

/** Category id for a link: by extension, then by the element it came from. */
export function linkCategory(url, tag = '') {
  const category = CATEGORY_OF_EXTENSION.get(linkExtension(url));
  if (category) return category;
  if (tag === 'img') return 'image';
  if (tag === 'video') return 'video';
  if (tag === 'audio') return 'audio';
  return 'other';
}

/** URL without its #fragment (fragments never change the downloaded file). */
function withoutHash(url) {
  const value = httpUrl(url);
  if (!value) return null;
  const parsed = new URL(value);
  parsed.hash = '';
  return parsed.href;
}

/**
 * Runs inside every frame of the tab (serialised by executeScript, so it
 * must be self-contained). Returns the frame's links.
 */
export function collectPageLinks(limit = 5000) {
  const out = [];
  const seen = new Set();
  const add = (raw, tag, text = '', download = '') => {
    if (out.length >= limit || typeof raw !== 'string' || !raw) return;
    let url;
    try {
      url = new URL(raw, document.baseURI);
    } catch {
      return;
    }
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return;
    url.hash = '';
    if (seen.has(url.href)) return;
    seen.add(url.href);
    out.push({
      url: url.href,
      tag,
      text: String(text || '').replace(/\s+/g, ' ').trim().slice(0, 200),
      download: String(download || '').slice(0, 240),
    });
  };
  for (const a of document.querySelectorAll('a[href], area[href]')) {
    add(a.href, 'a', a.textContent || a.title || a.getAttribute('aria-label') || '', a.getAttribute('download') || '');
  }
  for (const media of document.querySelectorAll('video, audio')) {
    const tag = media.localName;
    add(media.currentSrc, tag, document.title);
    if (media.getAttribute('src')) add(media.src, tag, document.title);
  }
  for (const source of document.querySelectorAll('source[src]')) {
    const parent = source.parentElement?.localName;
    add(source.src, parent === 'audio' ? 'audio' : parent === 'video' ? 'video' : 'source', source.type || '');
  }
  for (const img of document.querySelectorAll('img')) {
    add(img.currentSrc || img.src, 'img', img.alt || '');
  }
  return {pageUrl: location.href, title: document.title, links: out};
}

/**
 * Merges executeScript results (one per frame) into a de-duplicated list.
 * Each link keeps the URL of the frame it was found in (used as Referer).
 */
export function mergeFrameLinks(results, {fallbackPage = '', limit = MAX_LINKS} = {}) {
  const merged = new Map();
  for (const frame of Array.isArray(results) ? results : []) {
    const data = frame?.result;
    if (!data || !Array.isArray(data.links)) continue;
    const page = httpUrl(data.pageUrl) || httpUrl(fallbackPage) || '';
    for (const link of data.links) {
      const url = withoutHash(link?.url);
      if (!url || merged.has(url)) continue;
      if (merged.size >= limit) break;
      const tag = String(link.tag || 'a');
      merged.set(url, {
        url,
        tag,
        text: String(link.text || '').slice(0, 200),
        download: String(link.download || '').slice(0, 240),
        page,
        category: linkCategory(url, tag),
        extension: linkExtension(url),
      });
    }
  }
  return [...merged.values()];
}

/** "mp4, .zip  pdf" → Set{"mp4","zip","pdf"} (empty set = no filter). */
export function parseExtensions(text) {
  return new Set(
    String(text || '')
      .toLowerCase()
      .split(/[\s,;|]+/)
      .map((part) => part.replace(/^\*?\./, '').trim())
      .filter(Boolean),
  );
}

/**
 * Filters grabbed links: extension list, free-text search (URL, link text,
 * file name) and "only this domain" (same host family as the page).
 */
export function filterLinks(links, {extensions = '', search = '', sameDomain = false, pageUrl = ''} = {}) {
  const wanted = extensions instanceof Set ? extensions : parseExtensions(extensions);
  const needle = String(search || '').trim().toLocaleLowerCase('tr');
  const family = sameDomain ? hostFamily(pageUrl) : '';
  return (Array.isArray(links) ? links : []).filter((link) => {
    if (wanted.size && !wanted.has(link.extension || linkExtension(link.url))) return false;
    if (family && hostFamily(link.url) !== family) return false;
    if (needle) {
      const haystack = `${link.url} ${link.text || ''} ${link.download || ''}`.toLocaleLowerCase('tr');
      let decoded = '';
      try {
        decoded = decodeURIComponent(link.url).toLocaleLowerCase('tr');
      } catch {
        /* ignore */
      }
      if (!haystack.includes(needle) && !decoded.includes(needle)) return false;
    }
    return true;
  });
}

/** Links grouped by category in LINK_CATEGORIES order (empty groups omitted). */
export function groupLinks(links) {
  const groups = new Map(LINK_CATEGORIES.map((category) => [category.id, []]));
  for (const link of Array.isArray(links) ? links : []) {
    (groups.get(link.category) || groups.get('other')).push(link);
  }
  return LINK_CATEGORIES.filter((category) => groups.get(category.id).length).map((category) => ({
    ...category,
    links: groups.get(category.id),
  }));
}

/**
 * Bodies for POST /api/downloads/bulk (≤ 500 items each). Cookies are read
 * once per host with chrome.cookies; every item carries its own
 * cookie / User-Agent / Referer headers and page_url.
 */
export async function buildBulkBodies({chrome, links, start = true, userAgent = '', chunk = BULK_CHUNK}) {
  const cookieMemo = new Map(); // host → Promise<string>
  const cookiesFor = (url) => {
    const host = new URL(url).host;
    if (!cookieMemo.has(host)) {
      cookieMemo.set(
        host,
        Promise.resolve()
          .then(() => chrome.cookies.getAll({url}))
          .then(cookieHeader, () => ''),
      );
    }
    return cookieMemo.get(host);
  };
  const items = [];
  for (const link of Array.isArray(links) ? links : []) {
    const url = httpUrl(link?.url);
    if (!url) continue;
    const page = httpUrl(link.page) || '';
    const item = {
      url,
      page_url: page,
      headers: {cookie: await cookiesFor(url), user_agent: userAgent, referer: page && page !== url ? page : ''},
    };
    const filename = String(link.download || '').trim();
    if (filename && !/[\\/]/.test(filename)) item.filename = filename.slice(0, 240);
    items.push(item);
  }
  const bodies = [];
  for (let index = 0; index < items.length; index += chunk) {
    bodies.push({items: items.slice(index, index + chunk), start: !!start, mode: 'auto', source: 'extension'});
  }
  return bodies;
}

/** Sends the selection; returns {created, duplicates} summed over chunks. */
export async function submitLinks({chrome, api, links, start = true, userAgent = ''}) {
  const bodies = await buildBulkBodies({chrome, links, start, userAgent});
  let created = 0;
  let duplicates = 0;
  for (const body of bodies) {
    const reply = await api.bulk(body);
    created += Array.isArray(reply?.created) ? reply.created.length : Number(reply?.created) || 0;
    duplicates += Number(reply?.duplicates) || 0;
  }
  return {created, duplicates};
}

/** Turkish result line: "12 indirme eklendi · 3 zaten vardı". */
export function bulkResultText({created = 0, duplicates = 0}, start = true) {
  const parts = [];
  if (created) parts.push(`${created} indirme ${start ? 'başlatıldı' : 'kuyruğa eklendi'}`);
  if (duplicates) parts.push(`${duplicates} zaten indiriliyordu`);
  return parts.join(' · ') || 'Yeni indirme eklenmedi.';
}

/* ------------------------ service worker side ------------------------ */

/**
 * Collects the links of a tab (all frames), stores them and opens the
 * grabber page in a ~900×640 popup window (a tab as fallback).
 * Returns {id, count}.
 */
export async function openGrabber(chrome, tab, {now = () => Date.now()} = {}) {
  const pageUrl = httpUrl(tab?.url);
  if (!Number.isInteger(tab?.id) || !pageUrl) throw new Error('Bu sayfada bağlantı toplanamaz.');
  let results;
  try {
    results = await chrome.scripting.executeScript({
      target: {tabId: tab.id, allFrames: true},
      func: collectPageLinks,
      args: [MAX_LINKS],
    });
  } catch {
    throw new Error('Bu sayfadaki bağlantılar okunamadı.');
  }
  const links = mergeFrameLinks(results, {fallbackPage: pageUrl});
  const id = `${now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  const record = {id, pageUrl, title: String(tab.title || '').slice(0, 300), links, createdAt: now()};

  let ids = [];
  try {
    const stored = await chrome.storage.session.get(GRAB_IDS_KEY);
    ids = Array.isArray(stored?.[GRAB_IDS_KEY]) ? stored[GRAB_IDS_KEY] : [];
  } catch {
    ids = [];
  }
  const keep = [...ids.filter((value) => value !== id), id].slice(-3);
  const drop = ids.filter((value) => !keep.includes(value)).map((value) => GRAB_KEY_PREFIX + value);
  await chrome.storage.session.set({[GRAB_KEY_PREFIX + id]: record, [GRAB_IDS_KEY]: keep});
  if (drop.length) await chrome.storage.session.remove(drop).catch(() => {});

  const url = chrome.runtime.getURL(`grabber.html?id=${encodeURIComponent(id)}`);
  try {
    await chrome.windows.create({url, type: 'popup', width: 900, height: 640, focused: true});
  } catch {
    await chrome.tabs.create({url, openerTabId: tab.id});
  }
  return {id, count: links.length};
}

/** Grabber page: loads a stored link list by id (null when missing). */
export async function loadGrab(chrome, id) {
  if (!id) return null;
  try {
    const stored = await chrome.storage.session.get(GRAB_KEY_PREFIX + id);
    return stored?.[GRAB_KEY_PREFIX + id] || null;
  } catch {
    return null;
  }
}
