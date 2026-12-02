/*
 * MultiTool local API client.
 *
 * No credentials of any kind: the server trusts this extension's fixed Origin
 * (chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk, from manifest "key").
 * When MultiTool is not running (network error), the native host
 * com.multitool.bridge is asked to start it, /api/health is polled and the
 * request is retried once.
 */

import {API_BASE, NATIVE_HOST} from './core.js';

const SETTINGS_CACHE_KEY = 'mtSettingsCache';
const LAST_SETTINGS_KEY = 'mtLastSettings';

export class ApiError extends Error {
  constructor(message, {status = 0, offline = false} = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.offline = offline;
  }
}

export const OFFLINE_MESSAGE = 'MultiTool çalışmıyor ve başlatılamadı. Uygulamayı açıp tekrar deneyin.';
export const BRIDGE_MESSAGE =
  'MultiTool başlatılamadı: yerel köprü bulunamadı. MultiTool kurulumunu (setup) bir kez çalıştırın.';

const defaultSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Runs an async storage call, ignoring failures (storage is best effort). */
async function quietly(fn) {
  try {
    return await fn();
  } catch {
    return undefined;
  }
}

function isNetworkError(error) {
  // fetch() rejects with TypeError when the connection is refused.
  return error instanceof TypeError;
}

export function createApi({
  chrome,
  fetchImpl = (...args) => fetch(...args),
  sleep = defaultSleep,
  now = () => Date.now(),
  base = API_BASE,
  startupTimeoutMs = 25000,
  pollIntervalMs = 500,
  settingsMaxAgeMs = 30000,
} = {}) {
  let launching = null;
  let settingsMemo = null; // {at, value}

  async function raw(path, {method = 'GET', body, timeoutMs = 15000} = {}) {
    const init = {
      method,
      credentials: 'omit',
      cache: 'no-store',
      headers: {},
    };
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    if (timeoutMs && typeof AbortSignal?.timeout === 'function') {
      init.signal = AbortSignal.timeout(timeoutMs);
    }
    return fetchImpl(base + path, init);
  }

  async function isRunning() {
    try {
      const response = await raw('/api/health', {timeoutMs: 2500});
      return response.ok;
    } catch {
      return false;
    }
  }

  async function health() {
    try {
      const response = await raw('/api/health', {timeoutMs: 2500});
      if (!response.ok) return null;
      return await response.json().catch(() => ({}));
    } catch {
      return null;
    }
  }

  async function waitForHealth(timeoutMs = startupTimeoutMs) {
    const deadline = now() + timeoutMs;
    while (now() < deadline) {
      if (await isRunning()) return true;
      await sleep(pollIntervalMs);
    }
    return isRunning();
  }

  /** Ask the native host to start MultiTool, then wait for /api/health. */
  function launch() {
    if (!launching) {
      launching = (async () => {
        let reply;
        try {
          reply = await chrome.runtime.sendNativeMessage(NATIVE_HOST, {command: 'launch'});
        } catch {
          throw new ApiError(BRIDGE_MESSAGE, {offline: true});
        }
        if (!reply || reply.ok !== true) {
          throw new ApiError(reply?.error ? String(reply.error) : BRIDGE_MESSAGE, {offline: true});
        }
        if (!(await waitForHealth())) throw new ApiError(OFFLINE_MESSAGE, {offline: true});
        return true;
      })().finally(() => {
        launching = null;
      });
    }
    return launching;
  }

  async function parse(response) {
    const data = await response.json().catch(() => null);
    if (response.ok) return data ?? {};
    const detail = data?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail) && detail[0]?.msg
          ? String(detail[0].msg)
          : `MultiTool isteği tamamlayamadı (${response.status}).`;
    throw new ApiError(message, {status: response.status});
  }

  /**
   * JSON request. `launch: false` makes it passive (never starts the app);
   * used for background reads such as settings or the popup poll.
   */
  async function request(path, {method = 'GET', body, timeoutMs, launch: allowLaunch = true} = {}) {
    let response;
    try {
      response = await raw(path, {method, body, timeoutMs});
    } catch (error) {
      if (!isNetworkError(error)) {
        throw new ApiError('MultiTool zamanında yanıt vermedi.', {offline: false});
      }
      if (!allowLaunch) throw new ApiError(OFFLINE_MESSAGE, {offline: true});
      await launch();
      try {
        response = await raw(path, {method, body, timeoutMs});
      } catch {
        throw new ApiError(OFFLINE_MESSAGE, {offline: true});
      }
    }
    return parse(response);
  }

  async function storeSettings(value) {
    settingsMemo = {at: now(), value};
    await quietly(() => chrome.storage.session.set({[SETTINGS_CACHE_KEY]: settingsMemo}));
    await quietly(() => chrome.storage.local.set({[LAST_SETTINGS_KEY]: value}));
    return value;
  }

  /** GET /api/settings with a ~30 s cache (memory + storage.session). */
  async function getSettings({maxAgeMs = settingsMaxAgeMs, launch: allowLaunch = false} = {}) {
    if (!settingsMemo) {
      const stored = await quietly(() => chrome.storage.session.get(SETTINGS_CACHE_KEY));
      if (stored?.[SETTINGS_CACHE_KEY]?.value) settingsMemo = stored[SETTINGS_CACHE_KEY];
    }
    if (settingsMemo && now() - settingsMemo.at < maxAgeMs) return settingsMemo.value;
    const value = await request('/api/settings', {launch: allowLaunch, timeoutMs: 5000});
    return storeSettings(value);
  }

  /** Last settings ever read from the server (survives restarts), or null. */
  async function lastKnownSettings() {
    if (settingsMemo?.value) return settingsMemo.value;
    const stored = await quietly(() => chrome.storage.local.get(LAST_SETTINGS_KEY));
    return stored?.[LAST_SETTINGS_KEY] || null;
  }

  async function invalidateSettings() {
    settingsMemo = null;
    await quietly(() => chrome.storage.session.remove(SETTINGS_CACHE_KEY));
  }

  async function putSettings(patch) {
    const value = await request('/api/settings', {method: 'PUT', body: patch, launch: false});
    return storeSettings(value);
  }

  return {
    request,
    raw,
    isRunning,
    health,
    launch,
    waitForHealth,
    getSettings,
    lastKnownSettings,
    invalidateSettings,
    putSettings,
    transcribe: (body) => request('/api/transcribe', {method: 'POST', body, timeoutMs: 30000}),
    createDownload: (body) => request('/api/downloads', {method: 'POST', body, timeoutMs: 30000}),
    probe: (body) => request('/api/media/probe', {method: 'POST', body, timeoutMs: 60000}),
    listDownloads: ({launch = false} = {}) => request('/api/downloads', {launch, timeoutMs: 5000}),
    downloadAction: (id, action) =>
      request(`/api/downloads/${encodeURIComponent(id)}/${action}`, {method: 'POST', body: {}}),
    openApp: (body = {}) => request('/api/app/open', {method: 'POST', body}),
    // v3.1
    bulk: (body) => request('/api/downloads/bulk', {method: 'POST', body, timeoutMs: 60000}),
    startCollection: (body) => request('/api/collections', {method: 'POST', body, timeoutMs: 15000}),
    previewCollection: (body) => request('/api/collections/preview', {method: 'POST', body, timeoutMs: 15000}),
    groupAction: (id, action) =>
      request(`/api/downloads/groups/${encodeURIComponent(id)}/${action}`, {method: 'POST', body: {}, timeoutMs: 20000}),
    collectionStatus: (id) => request(`/api/collections/${encodeURIComponent(id)}`, {launch: false, timeoutMs: 10000}),
    refreshDownload: (id, body) =>
      request(`/api/downloads/${encodeURIComponent(id)}/refresh`, {method: 'POST', body, timeoutMs: 30000}),
    openWindow: (id) => request(`/api/downloads/${encodeURIComponent(id)}/window`, {method: 'POST', body: {}}),
    startQueue: () => request('/api/downloads/start-queue', {method: 'POST', body: {}}),
    stopQueue: () => request('/api/downloads/stop-queue', {method: 'POST', body: {}, launch: false}),
    stats: () => request('/api/stats', {launch: false, timeoutMs: 5000}),
  };
}
