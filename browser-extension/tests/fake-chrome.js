/* Minimal fake `chrome` + fetch for dependency-free node:test suites. */

export function fakeEvent() {
  const listeners = [];
  return {
    listeners,
    addListener(fn) {
      listeners.push(fn);
    },
    removeListener(fn) {
      const index = listeners.indexOf(fn);
      if (index >= 0) listeners.splice(index, 1);
    },
    dispatch(...args) {
      return listeners.map((fn) => fn(...args));
    },
  };
}

function storageArea() {
  const data = {};
  return {
    data,
    async get(key) {
      if (key === null || key === undefined) return {...data};
      const keys = Array.isArray(key) ? key : [key];
      return Object.fromEntries(keys.filter((k) => k in data).map((k) => [k, structuredClone(data[k])]));
    },
    async set(values) {
      Object.assign(data, structuredClone(values));
    },
    async remove(key) {
      for (const k of Array.isArray(key) ? key : [key]) delete data[k];
    },
  };
}

export function createFakeChrome({nativeReply = {ok: true}, cookies = [], tabs = {}, frames = null} = {}) {
  const calls = [];
  const log = (name, ...args) => calls.push({name, args});
  const chrome = {
    calls,
    runtime: {
      id: 'lebhcafakliahpambbkdkdeocmjiehlk',
      lastError: undefined,
      onInstalled: fakeEvent(),
      onMessage: fakeEvent(),
      onStartup: fakeEvent(),
      nativeReply,
      async sendNativeMessage(host, message) {
        log('sendNativeMessage', host, message);
        const reply = typeof chrome.runtime.nativeReply === 'function'
          ? chrome.runtime.nativeReply(host, message)
          : chrome.runtime.nativeReply;
        if (reply instanceof Error) throw reply;
        return reply;
      },
      async sendMessage(message) {
        log('runtime.sendMessage', message);
        return {};
      },
      getManifest: () => ({version: '3.6.1'}),
      getURL: (path) => `chrome-extension://lebhcafakliahpambbkdkdeocmjiehlk/${path}`,
    },
    storage: {
      local: storageArea(),
      session: storageArea(),
      onChanged: fakeEvent(),
    },
    downloads: {
      onCreated: fakeEvent(),
      async pause(id) {
        log('downloads.pause', id);
      },
      async resume(id) {
        log('downloads.resume', id);
      },
      async cancel(id) {
        log('downloads.cancel', id);
      },
      async erase(query) {
        log('downloads.erase', query);
        return [query.id];
      },
    },
    cookies: {
      async getAll(details) {
        log('cookies.getAll', details);
        return typeof cookies === 'function' ? cookies(details) : cookies;
      },
    },
    notifications: {
      onClicked: fakeEvent(),
      async create(id, options) {
        log('notifications.create', id, options);
        return id;
      },
      async clear(id) {
        log('notifications.clear', id);
        return true;
      },
    },
    contextMenus: {
      onClicked: fakeEvent(),
      async removeAll() {
        log('contextMenus.removeAll');
      },
      create(item, callback) {
        log('contextMenus.create', item);
        callback?.();
        return item.id;
      },
    },
    webRequest: {onHeadersReceived: fakeEvent()},
    scripting: {
      frames,
      async executeScript(injection) {
        log('scripting.executeScript', injection);
        const value = chrome.scripting.frames;
        if (value instanceof Error) throw value;
        return typeof value === 'function' ? value(injection) : value || [];
      },
    },
    windows: {
      async create(options) {
        log('windows.create', options);
        return {id: 100, ...options};
      },
    },
    tabs: {
      onRemoved: fakeEvent(),
      onUpdated: fakeEvent(),
      async get(id) {
        if (!(id in tabs)) throw new Error('no tab');
        return tabs[id];
      },
      async create(options) {
        log('tabs.create', options);
        return {id: 200, ...options};
      },
      async query(query) {
        log('tabs.query', query);
        return Object.values(tabs).filter((tab) => tab.active);
      },
    },
  };
  chrome.callsOf = (name) => calls.filter((call) => call.name === name);
  return chrome;
}

/**
 * Fake fetch. `routes` maps "METHOD /path" → handler(body, init) returning
 * {status, json} or throwing. `offline()` makes every request fail with
 * TypeError (connection refused) until `online()`.
 */
export function createFakeFetch(routes = {}) {
  const requests = [];
  let down = false;
  async function fetchImpl(url, init = {}) {
    const method = init.method || 'GET';
    const path = new URL(url).pathname;
    const body = init.body ? JSON.parse(init.body) : undefined;
    requests.push({url, path, method, body, init});
    if (down) throw new TypeError('fetch failed');
    const handler = routes[`${method} ${path}`];
    if (!handler) return response(404, {detail: 'Bulunamadı'});
    const result = await handler(body, init);
    return response(result?.status ?? 200, result?.json ?? {});
  }
  function response(status, json) {
    return {
      ok: status >= 200 && status < 300,
      status,
      async json() {
        return structuredClone(json);
      },
    };
  }
  fetchImpl.requests = requests;
  fetchImpl.offline = () => {
    down = true;
  };
  fetchImpl.online = () => {
    down = false;
  };
  fetchImpl.of = (method, path) => requests.filter((r) => r.method === method && r.path === path);
  return fetchImpl;
}

export const SETTINGS = Object.freeze({
  transcribe: {model: 'medium', language: 'tr', transcription_profile: 'lecture', hotwords: ''},
  download: {
    connections: 8,
    max_concurrent: 3,
    media_kind: 'video',
    audio_format: 'auto',
    video_format: 'mp4',
    video_height: 0,
    speed_limit_kbps: 0,
    sort_into_folders: false,
  },
  capture: {enabled: true, min_size_mb: 1, skip_extensions: ['html', 'htm', 'php', 'json', 'xml', 'txt']},
  ui: {theme: 'dark', last_view: 'downloads'},
});

export const noSleep = async () => {};
