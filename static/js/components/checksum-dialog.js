// "Sağlama değeri" dialog: pick MD5 / SHA-1 / SHA-256 → POST /api/downloads/{id}/checksum (202),
// follow record.checksum through list polling, then show the value with copy + compare.

import { enc, post } from '../api.js';
import { byId, copyText, setHidden, setText } from '../dom.js';
import { algoLabel, compareChecksum, displayName } from '../logic/downloads.js';
import { closeOnBackdrop } from './dialogs.js';
import { segmented } from './segmented.js';
import { toast, toastError } from './toast.js';

const el = id => byId(id);
let algoControl = null;
let current = null;            // record shown in the dialog
const waiting = new Set();     // record ids whose checksum we started and still wait for

function wire() {
  const dialog = el('checksum-dialog');
  closeOnBackdrop(dialog);
  algoControl = segmented(el('ck-algo'));
  el('ck-close').addEventListener('click', () => dialog.close());
  el('ck-dismiss').addEventListener('click', () => dialog.close());
  el('ck-other').addEventListener('click', () => showView('choose'));
  el('ck-form').addEventListener('submit', event => {
    event.preventDefault();
    start();
  });
  el('ck-copy').addEventListener('click', async () => {
    const value = el('ck-value').textContent;
    toast(await copyText(value) ? 'Sağlama değeri panoya kopyalandı.' : 'Panoya erişilemedi.', { type: 'success' });
  });
  el('ck-compare').addEventListener('input', renderCompare);
  dialog.addEventListener('close', () => { current = null; });
}

function showView(name) {
  setHidden(el('ck-choose'), name !== 'choose');
  setHidden(el('ck-running'), name !== 'running');
  setHidden(el('ck-result'), name !== 'result');
  setHidden(el('ck-start'), name !== 'choose');
  setHidden(el('ck-other'), name !== 'result');
  setHidden(el('ck-error'), true);
  if (name === 'choose') el('ck-algo').querySelector('[aria-checked="true"]')?.focus();
}

function renderCompare() {
  const verdict = compareChecksum(el('ck-compare').value, el('ck-value').textContent);
  const match = el('ck-match');
  match.dataset.tone = verdict === 'match' ? 'success' : 'danger';
  setText(match, verdict === 'match' ? '✓ Değerler eşleşiyor: dosya sağlam.'
    : verdict === 'mismatch' ? '✗ Değerler farklı: dosya bozuk ya da değiştirilmiş olabilir.' : '');
  setHidden(match, !verdict);
}

function renderRecord(record) {
  const checksum = record.checksum;
  setText(el('ck-file'), displayName(record));
  if (checksum?.status === 'done' && checksum.value) {
    setText(el('ck-value-label'), algoLabel(checksum.algo));
    setText(el('ck-value'), checksum.value);
    if (el('ck-result').hidden) {
      el('ck-compare').value = '';
      renderCompare();
      showView('result');
      el('ck-copy').focus();
    }
  } else if (checksum?.status === 'running') {
    setText(el('ck-running-text'), `${algoLabel(checksum.algo)} hesaplanıyor…`);
    if (el('ck-running').hidden) showView('running');
  } else if (checksum?.status === 'error' && !el('ck-running').hidden) {
    showView('choose');
    setText(el('ck-error'), 'Sağlama değeri hesaplanamadı. Dosya taşınmış ya da silinmiş olabilir.');
    setHidden(el('ck-error'), false);
  }
}

async function start() {
  if (!current) return;
  const algo = algoControl.value || 'sha256';
  el('ck-start').disabled = true;
  try {
    const result = await post(`/api/downloads/${enc(current.id)}/checksum`, { algo });
    waiting.add(current.id);
    const record = result && result.id ? result : { ...current, checksum: { algo, status: 'running', value: null } };
    current = record;
    showView('running');
    setText(el('ck-running-text'), `${algoLabel(algo)} hesaplanıyor…`);
    renderRecord(record);
  } catch (error) {
    toastError(error);
  } finally {
    el('ck-start').disabled = false;
  }
}

/** Open for a completed record: shows the existing value, or the algorithm choice. */
export function openChecksumDialog(record) {
  if (!algoControl) wire();
  current = record;
  const dialog = el('checksum-dialog');
  setText(el('ck-file'), displayName(record));
  if (record.checksum?.status === 'done' || record.checksum?.status === 'running') {
    el('ck-result').hidden = true;
    el('ck-running').hidden = true;
    renderRecord(record);
  } else {
    if (record.checksum?.algo) algoControl.set(record.checksum.algo);
    showView('choose');
  }
  if (!dialog.open) dialog.showModal();
  if (!el('ck-choose').hidden) el('ck-algo').querySelector('[aria-checked="true"]')?.focus();
}

/**
 * Called on every list refresh. Keeps an open dialog in sync and, when a checksum we
 * started finishes while the dialog is closed, brings up the result.
 */
export function syncChecksum(records) {
  if (!waiting.size && !current) return;
  for (const record of records) {
    if (current && record.id === current.id) {
      current = record;
      renderRecord(record);
    }
    if (!waiting.has(record.id)) continue;
    const status = record.checksum?.status;
    if (status === 'done' || status === 'error') {
      waiting.delete(record.id);
      if (current?.id === record.id) continue;
      if (status === 'error') toast(`${displayName(record)}: sağlama değeri hesaplanamadı.`, { type: 'error' });
      else if (document.querySelector('dialog[open]')) toast(`${algoLabel(record.checksum.algo)} hazır: ${displayName(record)}`, { type: 'success' });
      else openChecksumDialog(record);
    }
  }
}
