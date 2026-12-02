// Queue a playlist / channel — or several playlists of a channel — with the same outputs.
// Shared by the main window's list dialog and the mini window.

import { collectionBody } from './logic/media.js';

const MAX_ENTRIES = 10000;

/**
 * data: a POST /api/media/list result; options: the collectionBody choices.
 * Playlists of a channel are read and queued one after the other, each in its own folder.
 * Returns {created, duplicates, skipped, folder, records, failed: [title]}.
 */
export async function submitCollections(post, data, selected, options, onStep = () => {}) {
  if (data.kind !== 'playlists') {
    const result = await post('/api/downloads/collection', collectionBody({ ...options, entries: data.entries, selected, title: data.title }));
    return { ...result, failed: [] };
  }
  const total = { created: 0, duplicates: 0, folder: options.targetDir || '', skipped: 0, records: [], failed: [] };
  const chosen = data.entries.filter(entry => selected.has(entry.url));
  for (const [index, playlist] of chosen.entries()) {
    onStep(index + 1, chosen.length, playlist.title);
    try {
      const list = await post('/api/media/list', { url: playlist.url, limit: MAX_ENTRIES });
      if (!list.entries.length) continue;
      const result = await post('/api/downloads/collection', collectionBody({ ...options, subfolder: true,
        entries: list.entries, selected: new Set(list.entries.map(entry => entry.url)), title: list.title || playlist.title }));
      total.created += result.created;
      total.duplicates += result.duplicates;
      total.skipped += result.skipped || 0;
      total.records.push(...(result.records || []));
    } catch {
      total.failed.push(playlist.title);
    }
  }
  if (chosen.length && total.failed.length === chosen.length) throw new Error('Oynatma listeleri okunamadı.');
  return total;
}
