/*
 * Browser download capture (IDM-like hand-over).
 *
 * chrome.downloads.onCreated → shouldCapture() → pause →
 *   a failed/paused MultiTool record for the same file? → POST
 *   /api/downloads/{id}/refresh (new address, resume where it stopped;
 *   409 → fall through) → otherwise POST /api/downloads {mode:"auto",
 *   source:"capture"} → success (also `duplicate: true`): cancel + erase +
 *   notification; any failure: resume, so the user never loses a download.
 *
 * chrome.downloads.onDeterminingFilename holds the browser's file-name step
 * (and with it the browser's own "Save as" dialog) until that decision: a
 * captured download never shows the browser dialog — MultiTool asks where to
 * save and only then starts; a download left to the browser continues normally.
 */

import {
  DUPLICATE_MESSAGE,
  basename,
  cookieHeader,
  downloadBody,
  downloadList,
  fileExtension,
  filenameHint,
  httpUrl,
  isLocalHost,
  normalizeFilename,
  sameHostFamily,
} from './core.js';

export const SKIP_TTL_MS = 30000;
export const NOTIFICATION_PREFIX = 'mt-capture:';
const SKIP_KEY = 'mtCaptureSkip';
const MIB = 1024 * 1024;

/** Known size of a DownloadItem in bytes, or null when unknown. */
export function knownSize(item) {
  for (const value of [item?.totalBytes, item?.fileSize]) {
    const size = Number(value);
    if (Number.isFinite(size) && size > 0) return size;
  }
  return null;
}

/**
 * Pure decision: should MultiTool take over this browser download?
 * Returns {capture: boolean, reason: string}.
 */
export function shouldCapture(item, settings, {skipUrls = new Set()} = {}) {
  const capture = settings?.capture;
  if (!capture || capture.enabled !== true) return {capture: false, reason: 'disabled'};
  if (!item || typeof item !== 'object') return {capture: false, reason: 'invalid'};
  if (item.byExtensionId) return {capture: false, reason: 'extension'};
  if (item.incognito) return {capture: false, reason: 'incognito'};
  if (item.state && item.state !== 'in_progress') return {capture: false, reason: 'state'};

  const raw = String(item.finalUrl || item.url || '');
  if (/^(blob|data|file|filesystem):/i.test(raw)) return {capture: false, reason: 'scheme'};
  const url = httpUrl(raw);
  if (!url) return {capture: false, reason: 'scheme'};
  if (isLocalHost(new URL(url).hostname)) return {capture: false, reason: 'local'};
  if (skipUrls.has(url) || (item.url && skipUrls.has(httpUrl(item.url)))) {
    return {capture: false, reason: 'skipped'};
  }

  const mime = String(item.mime || '').toLowerCase();
  if (mime.startsWith('text/html') || mime === 'application/xhtml+xml') {
    return {capture: false, reason: 'html'};
  }

  const skip = (Array.isArray(capture.skip_extensions) ? capture.skip_extensions : [])
    .map((value) => String(value).toLowerCase().replace(/^\./, ''));
  const name = filenameHint(item);
  const extension = fileExtension(name);
  if (extension && skip.includes(extension)) return {capture: false, reason: 'extension-skipped'};

  const size = knownSize(item);
  const minimum = Math.max(0, Number(capture.min_size_mb) || 0) * MIB;
  if (size !== null && size < minimum) return {capture: false, reason: 'small'};

  return {capture: true, reason: 'ok'};
}

const REFRESHABLE = new Set(['failed', 'paused']);

/**
 * "Refresh download address" (IDM): the MultiTool record a new browser
 * download most likely continues, or null. A record qualifies when its
 * status is failed|paused, it is a plain file download, and
 *  - the file names match (case-insensitive, ignoring " (1)" suffixes) and
 *    the hosts are of the same family or the record knows its size (the
 *    server then verifies the size and answers 409 on a mismatch), or
 *  - the known sizes are equal and the hosts are of the same family.
 * The strongest match wins (name + size > name + host > name > size + host),
 * newest first on ties (the API lists newest first).
 */
export function findRefreshTarget(records, item) {
  const url = httpUrl(item?.finalUrl || item?.url);
  if (!url) return null;
  const hint = filenameHint(item);
  const name = fileExtension(hint) ? normalizeFilename(hint) : '';
  const size = knownSize(item) || 0;
  let best = null;
  let bestScore = 0;
  for (const record of downloadList(records)) {
    if (!record?.id || !REFRESHABLE.has(record.status) || record.kind === 'media') continue;
    const total = Number(record.total_bytes) || 0;
    const family = sameHostFamily(record.url, url);
    const nameMatch = !!name && normalizeFilename(record.filename) === name;
    const sizeMatch = size > 0 && total === size;
    let score = 0;
    if (nameMatch && sizeMatch) score = 4;
    else if (nameMatch && family) score = 3;
    else if (nameMatch && total > 0) score = 2;
    else if (sizeMatch && family) score = 1;
    if (score > bestScore) {
      best = record;
      bestScore = score;
    }
  }
  return best;
}

/** Cookie / User-Agent / Referer headers for a URL, gathered from the browser. */
export async function collectHeaders(chrome, url, {referer = '', userAgent = ''} = {}) {
  let cookies = [];
  try {
    cookies = await chrome.cookies.getAll({url});
  } catch {
    cookies = [];
  }
  return {cookie: cookieHeader(cookies), user_agent: userAgent, referer: referer || ''};
}

export function createCapture({chrome, api, userAgent = '', now = () => Date.now()}) {
  const handled = new Set();
  let skipMemo = null; // Map<url, expiresAt>

  async function loadSkips() {
    if (!skipMemo) {
      skipMemo = new Map();
      try {
        const stored = await chrome.storage.session.get(SKIP_KEY);
        for (const [url, expires] of Object.entries(stored?.[SKIP_KEY] || {})) {
          skipMemo.set(url, Number(expires));
        }
      } catch {
        /* ignore */
      }
    }
    const current = now();
    for (const [url, expires] of skipMemo) if (expires <= current) skipMemo.delete(url);
    return skipMemo;
  }

  async function saveSkips() {
    try {
      await chrome.storage.session.set({[SKIP_KEY]: Object.fromEntries(skipMemo || [])});
    } catch {
      /* ignore */
    }
  }

  /** Leave the next browser download of `url` to the browser (e.g. Alt+click). */
  async function skipUrl(url, ttlMs = SKIP_TTL_MS) {
    const normalized = httpUrl(url);
    if (!normalized) return false;
    const skips = await loadSkips();
    skips.set(normalized, now() + ttlMs);
    await saveSkips();
    return true;
  }

  async function readSettings() {
    try {
      return await api.getSettings({launch: false});
    } catch {
      // MultiTool is not running: honour the last known preference; the
      // POST below will start it through the native host if needed.
      return api.lastKnownSettings();
    }
  }

  async function notify(message) {
    try {
      await chrome.notifications.create(`${NOTIFICATION_PREFIX}${now()}`, {
        type: 'basic',
        iconUrl: 'icon128.png',
        title: 'MultiTool',
        message,
        contextMessage: 'Görmek için tıklayın',
      });
    } catch {
      /* notifications are best effort */
    }
  }

  /** Failed/paused record this download continues (null when none / MT unreachable). */
  async function refreshTarget(item) {
    try {
      return findRefreshTarget(await api.listDownloads({launch: true}), item);
    } catch {
      return null;
    }
  }

  /** POST /refresh for a matching record; null → create a new download instead. */
  async function tryRefresh(item, url, headers) {
    const target = await refreshTarget(item);
    if (!target) return null;
    try {
      const record = await api.refreshDownload(target.id, {url, headers});
      return record && typeof record === 'object' && record.id ? record : {...target, ...(record || {})};
    } catch {
      // 409 (different file behind the new address) or any other failure:
      // fall back to a normal new download.
      return null;
    }
  }

  const pending = new Map(); // download id → Promise<outcome>

  /** Run the capture decision once per download; later callers share the result. */
  function decide(item) {
    if (pending.has(item.id)) return pending.get(item.id);
    handled.add(item.id);
    const promise = capture(item);
    pending.set(item.id, promise);
    promise.finally(() => {
      const timer = setTimeout(() => pending.delete(item.id), 60000);
      timer?.unref?.(); // never keeps a test process alive
    });
    return promise;
  }

  /** chrome.downloads.onCreated handler. Resolves to the outcome (for tests/logs). */
  async function onCreated(item) {
    if (!item || handled.has(item.id)) return {captured: false, reason: 'duplicate'};
    return decide(item);
  }

  /**
   * chrome.downloads.onDeterminingFilename handler: returns true (asynchronous
   * suggest). The browser's file name / "Save as" step continues only when
   * MultiTool did not take the download.
   */
  function onDeterminingFilename(item, suggest) {
    const release = () => {
      try {
        suggest();
      } catch {
        /* the download is gone */
      }
    };
    if (!item) {
      release();
      return false;
    }
    const outcome = pending.get(item.id) || (handled.has(item.id) ? null : decide(item));
    if (!outcome) {
      release();
      return false;
    }
    outcome.then((result) => {
      if (!result?.captured) release();
    }, release);
    return true;
  }

  async function capture(item) {
    try {
      const skips = await loadSkips();
      const settings = await readSettings();
      const decision = shouldCapture(item, settings, {skipUrls: new Set(skips.keys())});
      if (!decision.capture) return {captured: false, reason: decision.reason};

      try {
        await chrome.downloads.pause(item.id);
      } catch {
        // Already finished or not pausable: leave it to the browser.
        return {captured: false, reason: 'not-pausable'};
      }

      const url = httpUrl(item.finalUrl || item.url);
      const filename = filenameHint(item);
      try {
        const headers = await collectHeaders(chrome, url, {referer: item.referrer, userAgent});
        const refreshed = await tryRefresh(item, url, headers);
        const record =
          refreshed ||
          (await api.createDownload(
            downloadBody({
              url,
              pageUrl: httpUrl(item.referrer) || '',
              filename,
              mode: 'auto',
              headers,
              source: 'capture',
            }),
          ));
        // MultiTool has the file now (new, refreshed or already running):
        // drop the browser copy exactly once.
        await chrome.downloads.cancel(item.id).catch(() => {});
        await chrome.downloads.erase({id: item.id}).catch(() => {});
        const shown = basename(record?.filename) || filename || url;
        if (refreshed) {
          await notify(`Adres yenilendi, indirme kaldığı yerden sürüyor: ${shown}`);
          return {captured: true, reason: 'refreshed', record};
        }
        if (record?.duplicate) {
          await notify(`${DUPLICATE_MESSAGE}: ${shown}`);
          return {captured: true, reason: 'already-downloading', record};
        }
        await notify(`MultiTool devraldı: ${shown}`);
        return {captured: true, reason: 'ok', record};
      } catch (error) {
        await chrome.downloads.resume(item.id).catch(() => {});
        return {captured: false, reason: 'failed', error: error?.message || String(error)};
      }
    } finally {
      // Ids are unique per browser profile; keep the set small.
      if (handled.size > 500) handled.clear();
    }
  }

  async function onNotificationClicked(notificationId) {
    if (!String(notificationId).startsWith(NOTIFICATION_PREFIX)) return false;
    try {
      await chrome.notifications.clear(notificationId);
    } catch {
      /* ignore */
    }
    try {
      await api.openApp({view: 'downloads'});
    } catch {
      /* ignore */
    }
    return true;
  }

  return {onCreated, onDeterminingFilename, onNotificationClicked, skipUrl};
}
