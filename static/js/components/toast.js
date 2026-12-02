// Toast notifications (bottom-right stack). Errors use role="alert".

import { byId, h, icon } from '../dom.js';

const MAX_TOASTS = 4;

export function toast(message, { type = 'info', timeout } = {}) {
  const host = byId('toasts');
  if (!host || !message) return;
  const duration = timeout ?? (type === 'error' ? 7000 : 3800);
  const glyph = type === 'error' ? 'alert' : type === 'success' ? 'check' : 'info';
  const close = h('button', { class: 'toast-close', type: 'button', 'aria-label': 'Bildirimi kapat' }, icon('x'));
  const node = h('div', { class: `toast toast-${type}`, role: type === 'error' ? 'alert' : 'status' },
    h('span', { class: 'toast-icon' }, icon(glyph)),
    h('p', { class: 'toast-text', text: String(message) }),
    close);
  const remove = () => {
    node.classList.add('leaving');
    setTimeout(() => node.remove(), 180);
  };
  close.addEventListener('click', remove);
  let timer = setTimeout(remove, duration);
  node.addEventListener('mouseenter', () => clearTimeout(timer));
  node.addEventListener('mouseleave', () => { timer = setTimeout(remove, 2000); });
  host.append(node);
  while (host.children.length > MAX_TOASTS) host.firstElementChild.remove();
}

export const toastError = error => toast(error?.message || String(error), { type: 'error' });
export const toastSuccess = message => toast(message, { type: 'success' });
