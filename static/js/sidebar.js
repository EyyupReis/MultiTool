// Sidebar: active nav item, badges, engine/connection health and version.

import { get } from './api.js';
import { $$, byId, setHidden, setText } from './dom.js';
import { emit, state } from './state.js';

export function setActiveNav(view) {
  for (const link of $$('.nav-item')) {
    const active = link.dataset.nav === view;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}

export function setBadge(name, count) {
  const badge = byId(`badge-${name}`);
  if (!badge) return;
  setText(badge, count > 99 ? '99+' : String(count));
  setHidden(badge, !count);
  badge.setAttribute('aria-label', `${count} etkin`);
}

function setMini(key, value) {
  const dot = document.querySelector(`.health-list [data-key="${key}"] .health-mini`);
  if (!dot) return;
  dot.dataset.state = value === true ? 'ok' : value === false ? 'bad' : 'pending';
  const item = dot.parentElement;
  const name = item.textContent.trim();
  item.title = value === true ? `${name}: hazır` : value === false ? `${name}: bulunamadı` : name;
}

function renderHealth() {
  const health = state.health;
  const dot = byId('health-dot');
  if (!state.online || !health) {
    dot.dataset.state = state.online ? 'pending' : 'bad';
    setText(byId('health-label'), state.online ? 'Bağlanıyor…' : 'Bağlantı yok');
    for (const key of ['engine_ready', 'ffmpeg', 'aria2']) setMini(key, state.online ? null : false);
    return;
  }
  const engine = health.engine_ready !== false;
  const ffmpeg = health.ffmpeg !== false;
  dot.dataset.state = engine && ffmpeg ? 'ok' : 'warn';
  setText(byId('health-label'), engine && ffmpeg ? 'Hazır' : 'Kurulum eksik');
  setMini('engine_ready', health.engine_ready === undefined ? null : Boolean(health.engine_ready));
  setMini('ffmpeg', health.ffmpeg === undefined ? null : Boolean(health.ffmpeg));
  setMini('aria2', health.aria2 === undefined ? null : Boolean(health.aria2));
  if (health.version) {
    setText(byId('app-version'), `v${health.version}`);
    setText(byId('about-version'), String(health.version));
  }
}

async function checkNetwork() {
  try {
    const net = await get('/api/network');
    const online = net.mode !== 'offline';
    setMini('network', online);
    const label = byId('network-label');
    setText(label, online ? (net.mode === 'proxy' ? 'İnternet · proxy/VPN' : 'İnternet · doğrudan') : 'İnternet yok');
    label.parentElement.title = net.label || '';
  } catch {
    setMini('network', null);
  }
}

export async function checkHealth() {
  try {
    state.health = await get('/api/health');
    state.online = true;
  } catch {
    state.online = false;
  }
  renderHealth();
  if (state.online) void checkNetwork();
  emit('health', state.health);
}

export function markOffline(offline) {
  if (state.online === !offline) return;
  state.online = !offline;
  renderHealth();
  if (!offline) checkHealth();
}

export function initSidebar() {
  renderHealth();
  checkHealth();
  setInterval(checkHealth, 30000);
}
