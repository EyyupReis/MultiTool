// Shared app state + tiny event bus + server-backed settings with debounced saves.

import { get, put } from './api.js';
import { DEFAULT_SETTINGS, createPatchQueue, deepMerge } from './logic/settings.js';

export const state = {
  settings: deepMerge({}, DEFAULT_SETTINGS),
  settingsLoaded: false,
  health: null,
  online: true,
  downloads: [],
  jobs: [],
  view: null,
};

const listeners = new Map();

export function on(event, handler) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(handler);
  return () => listeners.get(event).delete(handler);
}

export function emit(event, payload) {
  for (const handler of listeners.get(event) || []) {
    try { handler(payload); } catch (error) { console.error(error); }
  }
}

let saveErrorHandler = () => {};
export function onSettingsSaveError(handler) {
  saveErrorHandler = handler;
}

const queue = createPatchQueue(async payload => {
  emit('settings-saving', payload);
  try {
    const saved = await put('/api/settings', payload);
    if (saved && typeof saved === 'object') {
      // Keep local edits made while this request was in flight.
      state.settings = deepMerge(deepMerge(DEFAULT_SETTINGS, saved), queue.pending() || {});
    }
    emit('settings-saved', state.settings);
    return saved;
  } catch (error) {
    saveErrorHandler(error);
    emit('settings-error', error);
    return null;
  }
}, { delay: 400 });

export async function loadSettings() {
  try {
    const data = await get('/api/settings');
    state.settings = deepMerge(DEFAULT_SETTINGS, data || {});
    state.settingsLoaded = true;
  } catch (error) {
    state.settingsLoaded = false;
    throw error;
  } finally {
    emit('settings', state.settings);
  }
  return state.settings;
}

/** Apply locally right away; persist via debounced PUT /api/settings (partial). */
export function updateSettings(patch, { silent = false } = {}) {
  state.settings = deepMerge(state.settings, patch);
  queue.queue(patch);
  if (!silent) emit('settings', state.settings);
}

export function flushSettings() {
  return queue.flush();
}
