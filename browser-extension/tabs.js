/*
 * Per-tab media candidates observed by webRequest, kept in
 * chrome.storage.session so they survive service-worker restarts.
 */

import {httpUrl} from './core.js';
import {mergeCandidates} from './sources.js';

const KEY_PREFIX = 'mtTab:';

export function createTabStore(chrome, {limit = 40} = {}) {
  const memo = new Map(); // tabId → {pageUrl, network: []}
  const writes = new Map(); // tabId → pending write promise chain

  const key = (tabId) => `${KEY_PREFIX}${tabId}`;

  async function get(tabId) {
    if (memo.has(tabId)) return memo.get(tabId);
    let state = {pageUrl: '', network: []};
    try {
      const stored = await chrome.storage.session.get(key(tabId));
      if (stored?.[key(tabId)]) state = stored[key(tabId)];
    } catch {
      /* ignore */
    }
    memo.set(tabId, state);
    return state;
  }

  function persist(tabId) {
    const previous = writes.get(tabId) || Promise.resolve();
    const next = previous
      .then(() => chrome.storage.session.set({[key(tabId)]: memo.get(tabId)}))
      .catch(() => {});
    writes.set(tabId, next);
    return next;
  }

  /** Adds network-observed candidates; resets when the page URL changed. */
  async function addNetwork(tabId, pageUrl, candidates) {
    const page = httpUrl(pageUrl) || '';
    const state = await get(tabId);
    const fresh = state.pageUrl === page ? state : {pageUrl: page, network: []};
    const before = fresh.network.length;
    const merged = mergeCandidates(fresh.network, candidates, limit);
    const changed = fresh !== state || merged.length !== before;
    fresh.network = merged;
    memo.set(tabId, fresh);
    if (changed) await persist(tabId);
    return fresh;
  }

  /** Network candidates for the tab, only if they belong to `pageUrl`. */
  async function network(tabId, pageUrl) {
    const state = await get(tabId);
    const page = httpUrl(pageUrl) || '';
    return state.pageUrl === page ? state.network : [];
  }

  async function clear(tabId) {
    memo.delete(tabId);
    try {
      await chrome.storage.session.remove(key(tabId));
    } catch {
      /* ignore */
    }
  }

  return {get, addNetwork, network, clear};
}
