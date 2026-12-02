// Entry point of the mini download window (static/mini.html).
//   /mini?id=<download id>   → live progress / completed view
//   /mini?add=<encoded url>  → "Bağlantı yakalandı" add dialog (clipboard monitor)
//   /mini?group=<id> or /mini?collection=<id>  → progress of a whole playlist / channel

import { byId } from '../dom.js';
import { startAdd } from './add.js';
import { startGroup } from './group.js';
import { startProgress } from './progress.js';
import { closeWindow, loadSettings, showMessage, watchTheme } from './shared.js';

function openProgress(id, note) {
  history.replaceState(null, '', `/mini?id=${encodeURIComponent(id)}`);
  startProgress(id, { note });
}

async function main() {
  watchTheme();
  byId('message-close').addEventListener('click', closeWindow);
  const params = new URLSearchParams(location.search);
  const id = params.get('id');
  const add = params.get('add');

  // Settings give the theme, folder, defaults and the auto-close flag. Don't block the
  // progress view on them for long (the server may be busy); add mode needs them.
  const pending = loadSettings();
  const group = params.get('group');
  const collection = params.get('collection');
  if (group || collection) {
    startGroup({ group: group || '', collection: collection || '' });
    return;
  }
  if (id) {
    startProgress(id);
    return;
  }
  if (add) {
    await pending;
    startAdd(add, { onStarted: openProgress });
    return;
  }
  document.title = 'MultiTool';
  showMessage('İndirme seçilmedi', 'Bu pencere bir indirmenin ilerlemesini göstermek için açılır.');
}

main();
