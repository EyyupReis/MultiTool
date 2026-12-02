// Global countdown banner for a pending "after done" power action (sleep / shutdown).
// Ticks locally every second between scheduler polls; "İptal" cancels on the server.

import { byId, setHidden, setText } from '../dom.js';
import { pendingActionText, secondsLeft } from '../logic/scheduler.js';
import { cancelPendingAction } from '../scheduler.js';
import { on } from '../state.js';
import { toast, toastError } from './toast.js';

let pending = null;
let tick = null;
let announced = '';

function render() {
  const banner = byId('power-banner');
  if (!pending) {
    clearInterval(tick);
    tick = null;
    setHidden(banner, true);
    return;
  }
  const seconds = secondsLeft(pending.deadline);
  setText(byId('power-text'), pendingActionText(pending.action, seconds));
  setText(byId('power-sub'), pending.action === 'sleep'
    ? 'Tüm indirmeler bitti. İptal etmezsen bilgisayar uyku moduna geçer.'
    : 'Tüm indirmeler bitti. İptal etmezsen bilgisayar kapatılır; kaydedilmemiş işlerini kaydet.');
  banner.dataset.action = pending.action;
  banner.dataset.urgent = String(seconds <= 10);
  if (banner.hidden) {
    setHidden(banner, false);
    byId('power-cancel').focus({ preventScroll: true });
  }
  // Announce once per countdown (not every second).
  const key = `${pending.action}|${pending.deadline}`;
  if (announced !== key) {
    announced = key;
    setText(byId('power-live'), `${pendingActionText(pending.action, seconds)}. İptal etmek için İptal düğmesine bas.`);
  }
  if (!tick) tick = setInterval(render, 1000);
}

export function initPowerBanner() {
  const button = byId('power-cancel');
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await cancelPendingAction();
      pending = null;
      render();
      toast('İşlem iptal edildi.', { type: 'success' });
    } catch (error) {
      toastError(error);
    } finally {
      button.disabled = false;
    }
  });
  on('scheduler', status => {
    const next = status?.pending_action;
    pending = next && next.deadline ? { action: next.action === 'sleep' ? 'sleep' : 'shutdown', deadline: next.deadline } : null;
    render();
  });
}
