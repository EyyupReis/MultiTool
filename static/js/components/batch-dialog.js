// "Toplu ekle": expand a pattern on the server (POST /api/downloads/batch-preview) or take a
// pasted URL list, show a checklist, then POST /api/downloads/bulk with start true/false.

import { post } from '../api.js';
import { byId, h, setHidden, setText } from '../dom.js';
import {
  BULK_LIMIT, bulkItems, bulkResultText, looksLikePattern, parseUrlList, selectionSummary, toggleAll,
} from '../logic/batch.js';
import { closeOnBackdrop } from './dialogs.js';
import { askFolder } from './folder-picker.js';
import { toast, toastError } from './toast.js';

const el = id => byId(id);
let wired = false;
let urls = [];
let selected = new Set();
let previewFor = '';
let requestId = 0;
let onAdded = () => {};

function wire() {
  wired = true;
  const dialog = el('batch-dialog');
  closeOnBackdrop(dialog);
  el('batch-close').addEventListener('click', () => dialog.close());
  el('batch-cancel').addEventListener('click', () => dialog.close());
  el('batch-preview').addEventListener('click', () => preview());
  el('batch-input').addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      preview();
    }
  });
  el('batch-input').addEventListener('input', () => {
    // The checklist belongs to the previewed text; editing invalidates it.
    if (el('batch-input').value.trim() !== previewFor) setPreview([], '');
  });
  el('batch-all').addEventListener('change', () => {
    selected = toggleAll(urls, selected);
    for (const box of el('batch-list').querySelectorAll('input[type="checkbox"]')) box.checked = selected.has(box.value);
    renderSelection();
  });
  el('batch-list').addEventListener('change', event => {
    const box = event.target.closest('input[type="checkbox"]');
    if (!box) return;
    if (box.checked) selected.add(box.value);
    else selected.delete(box.value);
    renderSelection();
  });
  el('batch-queue').addEventListener('click', () => submit(false));
  el('batch-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!urls.length) preview();
    else submit(true);
  });
  dialog.addEventListener('close', () => { requestId += 1; });
}

function setPreview(list, source) {
  urls = list;
  selected = new Set(list);
  previewFor = source;
  const items = list.map((url, index) => {
    const id = `batch-url-${index}`;
    return h('li', { class: 'batch-item' },
      h('input', { type: 'checkbox', id, value: url, checked: true }),
      h('label', { for: id, text: url, title: url }));
  });
  el('batch-list').replaceChildren(...items);
  setHidden(el('batch-result'), list.length === 0);
  renderSelection();
}

function renderSelection() {
  const summary = selectionSummary(urls, selected);
  const all = el('batch-all');
  all.checked = summary.all;
  all.indeterminate = summary.indeterminate;
  setText(el('batch-count'), `${summary.count} / ${summary.total} seçili`);
  el('batch-count').dataset.tone = summary.overLimit ? 'warning' : '';
  const disabled = summary.none;
  el('batch-start').disabled = disabled;
  el('batch-queue').disabled = disabled;
  if (summary.overLimit) setText(el('batch-status'), `Tek seferde en çok ${BULK_LIMIT} bağlantı eklenir; ilk ${BULK_LIMIT} tanesi gönderilecek.`);
}

async function preview() {
  const text = el('batch-input').value.trim();
  if (!text) {
    setText(el('batch-status'), 'Önce bir desen ya da bağlantı yaz.');
    el('batch-input').focus();
    return;
  }
  const id = ++requestId;
  if (looksLikePattern(text)) {
    setText(el('batch-status'), 'Desen genişletiliyor…');
    el('batch-preview').disabled = true;
    try {
      const result = await post('/api/downloads/batch-preview', { pattern: text });
      if (id !== requestId) return;
      const list = Array.isArray(result?.urls) ? result.urls : [];
      setPreview(list, text);
      setText(el('batch-status'), list.length ? `${result.count ?? list.length} bağlantı bulundu.` : 'Desen hiçbir bağlantı üretmedi.');
    } catch (error) {
      if (id !== requestId) return;
      setPreview([], '');
      setText(el('batch-status'), error.status === 422 ? `Desen geçersiz: ${error.message}` : error.message);
    } finally {
      el('batch-preview').disabled = false;
    }
    return;
  }
  const list = parseUrlList(text);
  setPreview(list, text);
  setText(el('batch-status'), list.length
    ? `${list.length} bağlantı bulundu.`
    : 'Geçerli bir http(s) bağlantısı ya da [1-20] gibi bir desen bulunamadı.');
}

async function submit(start) {
  const items = bulkItems(urls, selected);
  if (!items.length) return;
  el('batch-start').disabled = true;
  el('batch-queue').disabled = true;
  try {
    const folder = await askFolder('Dosyalar nereye kaydedilsin?');
    if (folder === null) {
      renderSelection();
      return;
    }
    const result = await post('/api/downloads/bulk', { items, start, mode: 'auto', source: 'app',
      target_dir: folder, ask_folder: false });
    el('batch-dialog').close();
    toast(bulkResultText(result, start), { type: 'success' });
    onAdded(result);
  } catch (error) {
    toastError(error);
    renderSelection();
  }
}

/** Open the dialog; `text` pre-fills (and previews) e.g. dropped or pasted URLs. */
export function openBatchDialog({ text = '', onCreated } = {}) {
  if (!wired) wire();
  onAdded = onCreated || (() => {});
  el('batch-input').value = text;
  setPreview([], '');
  setText(el('batch-status'), '');
  const dialog = el('batch-dialog');
  if (!dialog.open) dialog.showModal();
  el('batch-input').focus();
  if (text.trim()) preview();
}
