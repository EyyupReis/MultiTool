// One shared popover menu, anchored to its trigger. Lives outside list rows so list
// re-renders never destroy an open menu. Keyboard: arrows, Home/End, Escape, Tab.

import { h, icon } from '../dom.js';

let menu = null;
let trigger = null;

function ensure() {
  if (menu) return menu;
  menu = h('div', { class: 'menu', role: 'menu', hidden: true });
  menu.addEventListener('keydown', onKeydown);
  document.body.append(menu);
  document.addEventListener('mousedown', event => {
    if (!menu.hidden && !menu.contains(event.target) && !trigger?.contains(event.target)) closeMenu(false);
  });
  window.addEventListener('resize', () => closeMenu(false));
  document.addEventListener('scroll', () => closeMenu(false), true);
  return menu;
}

function items() {
  return [...menu.querySelectorAll('[role="menuitem"]:not([disabled])')];
}

function onKeydown(event) {
  const list = items();
  const index = list.indexOf(document.activeElement);
  if (event.key === 'ArrowDown') { event.preventDefault(); list[(index + 1) % list.length]?.focus(); }
  else if (event.key === 'ArrowUp') { event.preventDefault(); list[(index - 1 + list.length) % list.length]?.focus(); }
  else if (event.key === 'Home') { event.preventDefault(); list[0]?.focus(); }
  else if (event.key === 'End') { event.preventDefault(); list[list.length - 1]?.focus(); }
  else if (event.key === 'Escape') { event.preventDefault(); closeMenu(true); }
  else if (event.key === 'Tab') closeMenu(false);
}

export function isMenuOpenFor(node) {
  return Boolean(menu && !menu.hidden && trigger === node);
}

export function closeMenu(restoreFocus = false) {
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  trigger?.setAttribute('aria-expanded', 'false');
  if (restoreFocus && trigger?.isConnected) trigger.focus();
  trigger = null;
}

/**
 * openMenu(button, [{label, icon, onSelect, danger, disabled} | 'separator'])
 * Toggles when the same trigger is clicked twice.
 */
export function openMenu(anchor, entries, { focusFirst = true } = {}) {
  ensure();
  if (isMenuOpenFor(anchor)) { closeMenu(true); return; }
  closeMenu(false);
  trigger = anchor;
  menu.replaceChildren(...entries.map(entry => {
    if (entry === 'separator') return h('div', { class: 'menu-sep', role: 'separator' });
    const button = h('button', {
      type: 'button', role: 'menuitem', class: `menu-item${entry.danger ? ' danger' : ''}`,
      disabled: entry.disabled, tabindex: '-1',
    }, entry.icon ? icon(entry.icon) : null, h('span', { text: entry.label }));
    button.addEventListener('click', () => {
      closeMenu(true);
      entry.onSelect?.();
    });
    return button;
  }));
  menu.hidden = false;
  anchor.setAttribute('aria-expanded', 'true');
  position(anchor);
  if (focusFirst) items()[0]?.focus();
}

function position(anchor) {
  const rect = anchor.getBoundingClientRect();
  const box = menu.getBoundingClientRect();
  const margin = 8;
  let top = rect.bottom + 4;
  if (top + box.height > window.innerHeight - margin) top = Math.max(margin, rect.top - box.height - 4);
  let left = rect.right - box.width;
  left = Math.min(Math.max(margin, left), window.innerWidth - box.width - margin);
  menu.style.top = `${Math.round(top)}px`;
  menu.style.left = `${Math.round(left)}px`;
}

/** Wire a trigger button: aria attributes + click opens entries from a callback. */
export function menuButton(label, getEntries) {
  const button = h('button', {
    type: 'button', class: 'icon-btn', 'aria-label': label, title: label,
    'aria-haspopup': 'menu', 'aria-expanded': 'false',
  }, icon('more'));
  button.addEventListener('click', () => openMenu(button, getEntries()));
  button.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown') { event.preventDefault(); openMenu(button, getEntries()); }
  });
  return button;
}
