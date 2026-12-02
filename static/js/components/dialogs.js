// Promise-based confirm / prompt dialogs on native <dialog> (focus trap + Escape for free).

import { byId, setHidden, setText } from '../dom.js';

/** Close a modal dialog when the backdrop (outside the box) is clicked. */
export function closeOnBackdrop(dialog, onClose) {
  dialog.addEventListener('mousedown', event => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    const outside = event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
    if (outside) (onClose || (() => dialog.close('cancel')))();
  });
}

function once(dialog) {
  return new Promise(resolve => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue), { once: true });
  });
}

let wired = false;
function wire() {
  if (wired) return;
  wired = true;
  for (const id of ['confirm-dialog', 'prompt-dialog']) closeOnBackdrop(byId(id));
}

/**
 * confirmDialog({title, message, confirmLabel, cancelLabel, danger, checkbox: 'Dosyayı da sil', alertOnly})
 * → {ok: boolean, checked: boolean}. alertOnly hides the cancel button (information only).
 */
export async function confirmDialog({ title, message = '', confirmLabel = 'Tamam', cancelLabel = 'Vazgeç', danger = false, checkbox = '', alertOnly = false }) {
  wire();
  const dialog = byId('confirm-dialog');
  setText(byId('confirm-title'), title);
  setText(byId('confirm-message'), message);
  setHidden(byId('confirm-message'), !message);
  const check = byId('confirm-check');
  check.checked = false;
  setText(byId('confirm-check-label'), checkbox);
  setHidden(byId('confirm-check-row'), !checkbox);
  const ok = byId('confirm-ok');
  setText(ok, confirmLabel);
  setText(byId('confirm-cancel'), cancelLabel);
  setHidden(byId('confirm-cancel'), alertOnly);
  ok.classList.toggle('btn-danger', danger);
  ok.classList.toggle('btn-primary', !danger);
  dialog.returnValue = 'cancel';
  dialog.showModal();
  (danger && !alertOnly ? byId('confirm-cancel') : ok).focus();
  const result = await once(dialog);
  return { ok: result === 'ok', checked: check.checked };
}

/**
 * promptDialog({title, label, value, message, placeholder, inputMode, suffix}) → string | null
 * `message` adds an explanation above the field; `suffix` shows a unit (e.g. "KB/sn").
 */
export async function promptDialog({
  title, label, value = '', confirmLabel = 'Kaydet', maxLength = 250,
  message = '', placeholder = '', inputMode = 'text', suffix = '',
}) {
  wire();
  const dialog = byId('prompt-dialog');
  const input = byId('prompt-input');
  setText(byId('prompt-title'), title);
  setText(byId('prompt-message'), message);
  setHidden(byId('prompt-message'), !message);
  setText(byId('prompt-label'), label);
  setText(byId('prompt-suffix'), suffix);
  setHidden(byId('prompt-suffix'), !suffix);
  byId('prompt-field').classList.toggle('has-suffix', Boolean(suffix));
  input.placeholder = placeholder;
  input.inputMode = inputMode;
  setText(byId('prompt-ok'), confirmLabel);
  input.maxLength = maxLength;
  input.value = value;
  dialog.returnValue = 'cancel';
  dialog.showModal();
  input.focus();
  input.select();
  const result = await once(dialog);
  return result === 'ok' ? input.value.trim() : null;
}
