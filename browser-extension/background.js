/*
 * MultiTool service worker — wiring only.
 *
 * MV3 service workers are stopped and restarted at any time, so every
 * listener is registered synchronously at module evaluation (see the
 * bottom of this file) and state lives in chrome.storage.session.
 */

import {createApi} from './api.js';
import {collectHeaders, createCapture, NOTIFICATION_PREFIX} from './capture.js';
import {
  DUPLICATE_MESSAGE,
  audioSummary,
  downloadBody,
  httpUrl,
  isLocalHost,
  modelLabel,
  transcribeBody,
  urlFilename,
  videoQualityOptions,
  youtubeList,
} from './core.js';
import {openGrabber} from './grab.js';
import {createMenus, menuAction} from './menus.js';
import {isMediaResponse, pickMenuUrl, rankCandidates} from './sources.js';
import {createTabStore} from './tabs.js';

const INFO_PREFIX = 'mt-info:';

function headerValue(headers, name) {
  const found = (headers || []).find((header) => header.name?.toLowerCase() === name);
  return found?.value || '';
}

export function registerBackground(chrome, {fetchImpl, sleep, now = () => Date.now(), userAgent} = {}) {
  const agent = userAgent ?? globalThis.navigator?.userAgent ?? '';
  const api = createApi({chrome, ...(fetchImpl && {fetchImpl}), ...(sleep && {sleep}), now});
  const capture = createCapture({chrome, api, userAgent: agent, now});
  const tabs = createTabStore(chrome);

  function requestHeaders(url, pageUrl) {
    const referer = pageUrl && pageUrl !== url ? pageUrl : '';
    return collectHeaders(chrome, url, {referer, userAgent: agent});
  }

  async function notify(message, {clickable = false} = {}) {
    try {
      await chrome.notifications.create(`${clickable ? NOTIFICATION_PREFIX : INFO_PREFIX}${now()}`, {
        type: 'basic',
        iconUrl: 'icon128.png',
        title: 'MultiTool',
        message,
      });
    } catch {
      /* best effort */
    }
  }

  /* ---------- actions shared by the overlay and the context menus ---------- */

  async function transcribe({url, pageUrl, title}) {
    const headers = await requestHeaders(url, pageUrl);
    // No model/language here on purpose: the server applies settings.transcribe.
    return api.transcribe(transcribeBody({url, pageUrl, title, headers, openApp: true}));
  }

  async function download({url, pageUrl, filename = '', mode = 'auto', media = null}) {
    const headers = await requestHeaders(url, pageUrl);
    return api.createDownload(
      downloadBody({url, pageUrl, filename, mode, media, headers, source: 'extension'}),
    );
  }

  async function probe({url, pageUrl}) {
    const headers = await requestHeaders(url, pageUrl);
    const catalog = await api.probe({url, page_url: pageUrl || '', headers});
    return {
      probe: catalog,
      videoOptions: videoQualityOptions(catalog),
      audioLabel: audioSummary(catalog),
    };
  }

  async function overlayInfo() {
    let settings = null;
    let online = true;
    try {
      settings = await api.getSettings({launch: false});
    } catch {
      online = false;
      settings = await api.lastKnownSettings();
    }
    const model = settings?.transcribe?.model || '';
    const download = settings?.download || {};
    return {
      online,
      model,
      modelLabel: modelLabel(model),
      defaults: {
        media_kind: download.media_kind || 'video',
        video_format: download.video_format || 'mp4',
        audio_format: download.audio_format || 'auto',
        video_height: Number(download.video_height) || 0,
      },
    };
  }

  /* ------------------------------- messages ------------------------------- */

  /**
   * Page of a content script message. `sender.url` stays at the address the document was
   * loaded with, so on sites that switch videos without a reload (YouTube) it names the
   * *first* video; the script reports its current address instead (same origin only).
   */
  function pageOf(message, sender, tabUrl) {
    const loaded = httpUrl(sender.url);
    const current = httpUrl(message.href);
    if (current && new URL(current).origin === new URL(loaded || tabUrl).origin) return current;
    return sender.frameId === 0 ? tabUrl : loaded || tabUrl;
  }

  /** A hover preview / mini player shows another video than the page: its own address (YouTube only). */
  function youtubeVideo(value, pageUrl) {
    const url = httpUrl(value);
    if (!url) return '';
    const {origin, pathname, searchParams} = new URL(url);
    if (origin !== 'https://www.youtube.com' || new URL(pageUrl).origin !== origin) return '';
    const id = pathname === '/watch' ? searchParams.get('v') : /^\/shorts\/([^/]+)/.exec(pathname)?.[1];
    return /^[A-Za-z0-9_-]{11}$/.test(id || '') ? `${origin}${pathname === '/watch' ? `/watch?v=${id}` : `/shorts/${id}`}` : '';
  }

  const listLimit = (value) => Math.max(0, Math.min(10000, Math.round(Number(value) || 0)));

  async function handleContentMessage(message, sender) {
    const tab = sender.tab;
    const tabUrl = httpUrl(tab?.url);
    if (!Number.isInteger(tab?.id) || !tabUrl) throw new Error('Bu sayfada MultiTool kullanılamaz.');
    const pageUrl = pageOf(message, sender, tabUrl);

    switch (message.type) {
      case 'mt:overlay-info':
        return overlayInfo();
      case 'mt:sources': {
        const dom = Array.isArray(message.dom) ? message.dom.slice(0, 50) : [];
        const perf = Array.isArray(message.perf) ? message.perf.slice(0, 50) : [];
        const network = [...perf, ...(await tabs.network(tab.id, tab.url))];
        return {candidates: rankCandidates({pageUrl: youtubeVideo(message.page, pageUrl) || pageUrl, dom, network})};
      }
      case 'mt:skip-capture':
        return {ok: await capture.skipUrl(message.url)};
      case 'mt:list-start': {
        const list = youtubeList(pageUrl);
        if (!list) throw new Error('Bu sayfa bir kanal ya da oynatma listesi değil.');
        const pick = (value, allowed) => (allowed.includes(value) ? value : allowed[0]);
        return api.startCollection({
          url: list,
          tab: pick(message.tab, ['all', 'videos', 'shorts', 'playlists']),
          output: pick(message.output, ['video', 'audio', 'transcript']),
          video_height: Math.max(0, Math.min(8640, Math.round(Number(message.height) || 0))),
          limit: listLimit(message.limit),
          confirm: true,
        });
      }
      case 'mt:list-preview': {
        const list = youtubeList(pageUrl);
        if (!list) throw new Error('Bu sayfa bir kanal ya da oynatma listesi değil.');
        const tabs = ['all', 'videos', 'shorts', 'playlists'];
        return api.previewCollection({
          url: list, tab: tabs.includes(message.tab) ? message.tab : 'all', limit: listLimit(message.limit),
        });
      }
      case 'mt:list-status':
        return api.collectionStatus(String(message.id || ''));
      case 'mt:list-action': {
        if (!['pause', 'resume', 'cancel', 'retry'].includes(message.action)) throw new Error('Bilinmeyen istek.');
        const job = await api.collectionStatus(String(message.id || ''));
        for (const group of job.groups || []) await api.groupAction(group, message.action);
        return api.collectionStatus(job.id);
      }
    }

    const url = httpUrl(message.url);
    if (!url) throw new Error('Geçerli bir HTTP/HTTPS medya adresi bulunamadı.');

    switch (message.type) {
      case 'mt:transcribe': {
        const result = await transcribe({url, pageUrl, title: message.title || tab.title || ''});
        return {ok: true, job: result?.job ?? null, settings_used: result?.settings_used ?? null};
      }
      case 'mt:probe':
        return probe({url, pageUrl});
      case 'mt:download': {
        const mode = ['file', 'media', 'auto'].includes(message.mode) ? message.mode : 'auto';
        const record = await download({
          url,
          pageUrl,
          mode,
          filename: typeof message.filename === 'string' ? message.filename.slice(0, 240) : '',
          media: message.media || null,
        });
        return {ok: true, download: record, duplicate: record?.duplicate === true};
      }
      default:
        throw new Error('Bilinmeyen istek.');
    }
  }

  async function handleExtensionMessage(message) {
    switch (message.type) {
      case 'mt:settings-changed':
        await api.invalidateSettings();
        return {ok: true};
      case 'mt:grab-links': {
        // From the popup: collect the links of the given (active) tab.
        if (!Number.isInteger(message.tabId)) throw new Error('Sekme bulunamadı.');
        const tab = await chrome.tabs.get(message.tabId);
        return {ok: true, ...(await openGrabber(chrome, tab, {now}))};
      }
      default:
        throw new Error('Bilinmeyen istek.');
    }
  }

  function onMessage(message, sender, respond) {
    if (sender?.id !== chrome.runtime.id || !message || typeof message.type !== 'string') return false;
    // Extension pages (popup, grabber — even when shown in a tab) vs. content scripts.
    const fromPage = !sender.tab || String(sender.url || '').startsWith(`chrome-extension://${chrome.runtime.id}/`);
    const work = fromPage ? handleExtensionMessage(message) : handleContentMessage(message, sender);
    work.then(respond, (error) => respond({error: error?.message || String(error)}));
    return true; // async response
  }

  /* ---------------------------- context menus ----------------------------- */

  async function onMenuClicked(info, tab) {
    const action = menuAction(info?.menuItemId);
    if (!action) return null;
    if (action === 'grab') {
      try {
        return await openGrabber(chrome, tab, {now});
      } catch (error) {
        await notify(error?.message || 'Bağlantılar toplanamadı.');
        return null;
      }
    }
    const pageUrl = httpUrl(info.frameUrl) || httpUrl(info.pageUrl) || httpUrl(tab?.url) || '';
    const network = Number.isInteger(tab?.id) ? await tabs.network(tab.id, tab.url) : [];
    const dom = httpUrl(info.srcUrl) ? [{url: info.srcUrl}] : [];
    const ranked = info.linkUrl ? [] : rankCandidates({pageUrl, dom, network});
    const url = pickMenuUrl({...info, pageUrl}, ranked);
    if (!url) {
      await notify('Bu öğe için indirilebilir bir adres bulunamadı.');
      return null;
    }
    try {
      if (action === 'transcribe') {
        return await transcribe({url, pageUrl, title: tab?.title || ''});
      }
      const record = await download({url, pageUrl});
      const name = record?.filename || urlFilename(url) || url;
      const text = record?.duplicate ? `${DUPLICATE_MESSAGE}: ${name}` : `İndirme MultiTool'a eklendi: ${name}`;
      await notify(text, {clickable: true});
      return record;
    } catch (error) {
      await notify(error?.message || 'MultiTool isteği tamamlayamadı.');
      return null;
    }
  }

  /* --------------------------- network sniffing --------------------------- */

  async function onHeadersReceived(details) {
    if (details.tabId < 0 || details.statusCode >= 400) return;
    const url = httpUrl(details.url);
    if (!url || isLocalHost(new URL(url).hostname)) return;
    const mime = headerValue(details.responseHeaders, 'content-type');
    if (!isMediaResponse(url, mime)) return;
    const tab = await chrome.tabs.get(details.tabId).catch(() => null);
    if (!httpUrl(tab?.url)) return;
    await tabs.addNetwork(details.tabId, tab.url, [{url, mime, origin: 'network'}]);
  }

  /* ------------------------------ listeners ------------------------------- */

  const quiet = (promise) => void Promise.resolve(promise).catch(() => {});

  chrome.runtime.onInstalled.addListener(() => {
    quiet(createMenus(chrome));
  });
  chrome.runtime.onMessage.addListener(onMessage);
  chrome.contextMenus.onClicked.addListener((info, tab) => quiet(onMenuClicked(info, tab)));
  chrome.downloads.onCreated.addListener((item) => quiet(capture.onCreated(item)));
  // Hold the browser's own "Save as" step until MultiTool decided (see capture.js).
  chrome.downloads.onDeterminingFilename?.addListener((item, suggest) =>
    capture.onDeterminingFilename(item, suggest),
  );
  chrome.notifications.onClicked.addListener((id) => {
    if (String(id).startsWith(INFO_PREFIX)) quiet(chrome.notifications.clear(id));
    else quiet(capture.onNotificationClicked(id));
  });
  chrome.webRequest.onHeadersReceived.addListener(
    (details) => quiet(onHeadersReceived(details)),
    {urls: ['http://*/*', 'https://*/*']},
    ['responseHeaders'],
  );
  chrome.tabs.onRemoved.addListener((tabId) => quiet(tabs.clear(tabId)));

  return {api, capture, tabs, onMessage, onMenuClicked, onHeadersReceived, handleContentMessage};
}

// Real extension: register everything synchronously at top level.
if (globalThis.chrome?.runtime?.id && globalThis.chrome?.downloads) {
  registerBackground(globalThis.chrome);
}
