/*
 * MultiTool overlay — runs in the isolated world only.
 *
 * Adds a small "MT ⤓" pill to the top-right corner of <video>/<audio>
 * elements (on hover; on video players such as YouTube it sits on the
 * player's corner and follows it into fullscreen). "MT" opens the menu
 * ("Yazıya dönüştür · <model>", "İndir"); the arrow opens the download view
 * directly (IDM's "download this video"): real qualities up to 8K from
 * POST /api/media/probe (labels computed by core.js in the service worker),
 * container choice, and best-original-quality audio.
 * Everything lives in one closed shadow root; the page cannot reach it.
 * Also: Alt+click on a link leaves that download to the browser.
 */
(() => {
  'use strict';

  if (globalThis.__multitoolOverlay) return;
  globalThis.__multitoolOverlay = true;

  const VIDEO_FORMATS = [
    ['mp4', 'MP4'],
    ['mkv', 'MKV'],
    ['webm', 'WebM'],
    ['auto', 'Otomatik'],
  ];
  const MEDIA_PATH = /\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|m4a|mp3|aac|wav|ogg|oga|opus|flac)$/i;
  const ICONS = {
    text: 'M4 6h16M4 10h16M4 14h10M4 18h7',
    download: 'M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 20h14',
    close: 'M6 6l12 12M18 6 6 18',
    back: 'M15 5l-7 7 7 7',
    audio: 'M9 18V5l11-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm11-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0z',
  };

  const STYLE = `
    :host { all: initial; }
    *, *::before, *::after { box-sizing: border-box; }
    .root {
      --bg: #0f1115; --surface: #171a21; --surface-2: #1e222b; --border: #2a2f3a;
      --text: #e8eaf0; --muted: #9aa3b2; --success: #34d399; --danger: #f87171;
      --accent: linear-gradient(135deg, #6d5dfc, #22d3ee);
      font: 13px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, "Noto Sans", sans-serif;
      color: var(--text);
    }
    .pill {
      position: fixed; pointer-events: auto; display: inline-flex; align-items: stretch;
      height: 26px; border-radius: 999px; overflow: hidden;
      background: var(--accent); color: #fff;
      box-shadow: 0 4px 16px rgba(0,0,0,.38), inset 0 0 0 1px rgba(255,255,255,.22);
      opacity: 0; visibility: hidden; transform: translateY(-3px) scale(.95);
      transition: opacity .16s ease, transform .16s ease, visibility 0s linear .16s;
    }
    .pill.show { opacity: .94; visibility: visible; transform: none; transition-delay: 0s; }
    .pill:hover, .pill.open { opacity: 1; box-shadow: 0 6px 20px rgba(109,93,252,.45), inset 0 0 0 1px rgba(255,255,255,.3); }
    .pill button { all: unset; display: inline-flex; align-items: center; cursor: pointer; color: #fff;
      font: 800 11.5px/1 system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, "Noto Sans", sans-serif; letter-spacing: .06em; }
    .pill .main { padding: 0 9px 0 11px; }
    .pill .quick { padding: 0 9px 0 7px; border-left: 1px solid rgba(255,255,255,.28); }
    .pill .quick svg { width: 14px; height: 14px; stroke-width: 2.4; }
    .pill button:hover { background: rgba(255,255,255,.14); }
    .pill { touch-action: none; cursor: grab; }
    .pill.dragging, .pill.dragging button { cursor: grabbing; }
    .pill.dragging { opacity: 1; transition: none; box-shadow: 0 10px 28px rgba(0,0,0,.5), inset 0 0 0 1px rgba(255,255,255,.4); }
    .pill button:focus-visible { outline: 2px solid #fff; outline-offset: -3px; }
    button:focus-visible, select:focus-visible, .link:focus-visible { outline: 2px solid #22d3ee; outline-offset: 2px; }
    .panel {
      position: fixed; pointer-events: auto; width: 304px; max-height: calc(100vh - 16px); overflow: auto;
      background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 12px;
      box-shadow: 0 20px 50px rgba(0,0,0,.55), 0 0 0 1px rgba(255,255,255,.02);
      animation: pop .14s ease;
    }
    @keyframes pop { from { opacity: 0; transform: translateY(-4px) scale(.98); } to { opacity: 1; transform: none; } }
    .head { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
    .logo { width: 22px; height: 22px; border-radius: 7px; background: var(--accent); color: #fff;
      display: grid; place-items: center; font-size: 9.5px; font-weight: 800; line-height: 1; letter-spacing: .04em; }
    .title { font-weight: 650; flex: 1; }
    .icon-btn { all: unset; cursor: pointer; width: 26px; height: 26px; display: grid; place-items: center;
      border-radius: 8px; color: var(--muted); }
    .icon-btn:hover { background: var(--surface-2); color: var(--text); }
    svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; flex: none; }
    .field { display: grid; gap: 4px; margin: 0 0 10px; }
    .label { color: var(--muted); font-size: 11.5px; font-weight: 600; letter-spacing: .02em; }
    select {
      width: 100%; appearance: none; background: var(--surface-2) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%239aa3b2' stroke-width='2.5' stroke-linecap='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E") no-repeat right 10px center;
      color: var(--text); border: 1px solid var(--border); border-radius: 9px; padding: 7px 30px 7px 10px;
      font: inherit; cursor: pointer;
    }
    select:disabled { opacity: .55; cursor: default; }
    .actions { display: grid; gap: 8px; }
    .btn {
      display: flex; align-items: center; gap: 9px; width: 100%; padding: 9px 12px; border-radius: 10px;
      border: 1px solid var(--border); background: var(--surface-2); color: var(--text);
      font-family: inherit; font-size: 13px; font-weight: 600; line-height: 1.2; cursor: pointer; text-align: left;
      transition: background .12s ease, border-color .12s ease, transform .06s ease;
    }
    .btn:hover { border-color: #3a4150; background: #232833; }
    .btn:active { transform: translateY(1px); }
    .btn:disabled { opacity: .55; cursor: progress; }
    .btn.primary { background: var(--accent); border-color: transparent; color: #fff; justify-content: center; }
    .btn.primary:hover { filter: brightness(1.08); }
    .btn .hint { margin-left: auto; color: var(--muted); font-weight: 500; font-size: 12px; }
    .segmented { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 3px; margin-bottom: 10px;
      background: var(--bg); border: 1px solid var(--border); border-radius: 10px; }
    .segmented button { all: unset; text-align: center; padding: 6px 0; border-radius: 7px; cursor: pointer;
      color: var(--muted); font-weight: 600; }
    .segmented button[aria-pressed="true"] { background: var(--surface-2); color: var(--text);
      box-shadow: inset 0 0 0 1px var(--border); }
    .back { all: unset; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; color: var(--muted);
      font-size: 12px; margin-bottom: 10px; }
    .back:hover { color: var(--text); }
    .meta { color: var(--muted); font-size: 12px; margin: -2px 0 10px; overflow-wrap: anywhere; }
    .status { margin-top: 10px; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; min-height: 0; }
    .status:empty { display: none; }
    .status.ok { color: var(--success); }
    .status.error { color: var(--danger); }
    .link { all: unset; cursor: pointer; color: #22d3ee; font-weight: 600; margin-left: 6px; text-decoration: underline; text-underline-offset: 2px; }
    .note { display: flex; align-items: center; gap: 8px; padding: 9px 10px; margin: 0 0 10px; border-radius: 9px;
      background: var(--surface-2); border: 1px solid var(--border); font-weight: 600; }
    .note small { color: var(--muted); font-weight: 500; margin-left: auto; white-space: nowrap; }
    .spinner { display: inline-block; width: 11px; height: 11px; margin-right: 6px; vertical-align: -1px;
      border: 2px solid rgba(154,163,178,.35); border-top-color: #22d3ee; border-radius: 50%;
      animation: spin .8s linear infinite; }
    @keyframes spin { to { transform: rotate(360deg); } }
    [hidden] { display: none !important; }
  `;

  /* -------------------------------- helpers -------------------------------- */

  const MODEL_LABELS = {tiny: 'Deneme', turbo: 'Hızlı', small: 'Dengeli', medium: 'Detaylı', 'large-v3': 'En detaylı'};
  const labelFor = (model) => MODEL_LABELS[model] || model;

  function httpUrl(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    try {
      const url = new URL(value, location.href);
      if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
      if (url.username || url.password) return null;
      return url.href;
    } catch {
      return null;
    }
  }

  async function send(message) {
    let reply;
    try {
      if (!chrome.runtime?.id) throw new Error('Extension context invalidated.');
      reply = await chrome.runtime.sendMessage({...message, href: location.href});
    } catch (error) {
      // The extension was reloaded while this page stayed open.
      if (/context invalidated/i.test(error?.message || '')) {
        throw new Error('Uzantı yenilendi. Bu sayfayı bir kez yenileyin (F5).');
      }
      throw error;
    }
    if (!reply) throw new Error('MultiTool uzantısı yanıt vermedi.');
    if (reply.error) throw new Error(reply.error);
    return reply;
  }

  function h(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat()) {
      if (child !== null && child !== undefined && child !== false) {
        node.append(child instanceof Node ? child : document.createTextNode(String(child)));
      }
    }
    return node;
  }

  function icon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', ICONS[name]);
    svg.append(path);
    return svg;
  }

  function fillSelect(select, options, selected) {
    select.replaceChildren(
      ...options.map(([value, label]) => h('option', {value: String(value), text: label})),
    );
    if (selected !== undefined && options.some(([value]) => String(value) === String(selected))) {
      select.value = String(selected);
    }
  }

  function formatBytes(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return '';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let size = value;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    return `${size.toFixed(unit === 0 || size >= 100 ? 0 : 1).replace('.', ',')} ${units[unit]}`;
  }

  function formatDuration(seconds) {
    const total = Math.round(Number(seconds));
    if (!Number.isFinite(total) || total <= 0) return '';
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = String(total % 60).padStart(2, '0');
    return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${secs}` : `${minutes}:${secs}`;
  }

  /** http(s) sources of a media element plus media-looking resource entries. */
  function discover(media) {
    const dom = [];
    const add = (url, mime = '') => {
      const href = httpUrl(url);
      if (href) dom.push({url: href, mime});
    };
    add(media.currentSrc);
    add(media.getAttribute('src') ? media.src : '');
    for (const source of media.querySelectorAll('source[src]')) add(source.src, source.type || '');

    const perf = [];
    for (const entry of performance.getEntriesByType('resource').slice(-300)) {
      const href = httpUrl(entry.name);
      if (!href) continue;
      try {
        if (MEDIA_PATH.test(new URL(href).pathname)) perf.push({url: href, mime: ''});
      } catch {
        /* ignore */
      }
    }
    return {dom, perf: perf.slice(-30)};
  }

  /* ------------------------- Alt+click → browser ------------------------- */

  document.addEventListener(
    'click',
    (event) => {
      if (!event.isTrusted || !event.altKey) return;
      const link = event.composedPath().find((node) => node instanceof HTMLAnchorElement && node.href);
      const url = link && httpUrl(link.href);
      if (url) send({type: 'mt:skip-capture', url}).catch(() => {});
    },
    true,
  );

  /* ------------------------------- overlay -------------------------------- */

  // Player containers whose corner is a better anchor than the <video> box
  // (letterboxed videos, custom controls). YouTube first.
  const PLAYER_SELECTOR = [
    '.html5-video-player',
    '.video-js',
    '.jwplayer',
    '.plyr',
    '.mejs__container',
    '.flowplayer',
    '.shaka-video-container',
    '.vp-video-wrapper',
  ].join(',');

  let enabled = false;
  let host = null;
  let shadow = null;
  let layer = null;
  let panel = null; // {media, node, close(), showView(view)}
  let frame = 0;
  let scanTimer = 0;
  let layoutTimer = 0;
  let observer = null;
  let pointer = {x: -1, y: -1};
  const pills = new Map(); // media element → pill group

  /* ------------------------- draggable position ------------------------- */
  // Press and drag the pill anywhere over the video; where it is dropped is kept for this
  // site (as fractions of the player, so it stays in the same spot at any size).
  // Right click puts it back to the default corner.
  const POSITION_KEY = `pillPosition:${location.hostname}`;
  const DRAG_THRESHOLD = 5;
  let savedPosition = null; // {fx, fy} in 0..1
  let drag = null;          // {pill, startX, startY, left, top, moved, position}
  let justDragged = false;

  const clamp01 = (value) => Math.min(1, Math.max(0, value));
  function validPosition(value) {
    return value && Number.isFinite(value.fx) && Number.isFinite(value.fy)
      ? {fx: clamp01(value.fx), fy: clamp01(value.fy)}
      : null;
  }
  try {
    chrome.storage.local.get(POSITION_KEY).then((stored) => {
      savedPosition = validPosition(stored?.[POSITION_KEY]);
      scheduleLayout();
    }, () => {});
  } catch {
    /* storage unavailable: default corner */
  }
  function savePosition(position) {
    savedPosition = position;
    try {
      if (position) chrome.storage.local.set({[POSITION_KEY]: position});
      else chrome.storage.local.remove(POSITION_KEY);
    } catch {
      /* best effort */
    }
  }

  /** YouTube hover previews keep mute / captions in the top-right corner. */
  function isPreview(media) {
    return !!media.closest?.('#inline-preview-player, ytd-video-preview, #video-preview, ytd-moving-thumbnail-renderer');
  }

  /** Free area inside the player where the pill may sit. */
  function track(rect, width) {
    const margin = 8;
    return {left: rect.left + margin, top: rect.top + margin,
      spanX: Math.max(0, rect.width - width - margin * 2), spanY: Math.max(0, rect.height - 26 - margin * 2)};
  }

  function makeDraggable(pill, media) {
    pill.title = 'Sürükleyerek taşı · sağ tık: varsayılan yere döndür';
    pill.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || !event.isTrusted) return;
      drag = {pill, media, startX: event.clientX, startY: event.clientY,
        left: parseFloat(pill.style.left) || 0, top: parseFloat(pill.style.top) || 0, moved: false, position: null};
      // Never capture the pointer here: a captured pointer sends the click to the pill itself,
      // so the buttons inside would never be clicked. It is captured once a drag really begins.
      addEventListener('pointermove', onMove, true);
      addEventListener('pointerup', finish, true);
      addEventListener('pointercancel', finish, true);
    });
    const onMove = (event) => {
      if (!drag || drag.pill !== pill) return;
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      if (!drag.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
      if (!drag.moved) {
        drag.moved = true;
        try {
          pill.setPointerCapture(event.pointerId);
        } catch {
          /* not capturable */
        }
        pill.classList.add('dragging');
        panel?.close();
      }
      const {rect} = mediaRect(media);
      const area = track(rect, pill.offsetWidth || 64);
      drag.position = {
        fx: area.spanX ? clamp01((drag.left + dx - area.left) / area.spanX) : 1,
        fy: area.spanY ? clamp01((drag.top + dy - area.top) / area.spanY) : 0,
      };
      scheduleLayout();
    };
    const finish = () => {
      removeEventListener('pointermove', onMove, true);
      removeEventListener('pointerup', finish, true);
      removeEventListener('pointercancel', finish, true);
      if (!drag || drag.pill !== pill) return;
      if (drag.moved && drag.position) {
        savePosition(drag.position);
        justDragged = true;            // the click that follows a drag must not open the menu
        setTimeout(() => (justDragged = false), 0);
      }
      pill.classList.remove('dragging');
      drag = null;
      scheduleLayout();
    };
    pill.addEventListener('click', (event) => {
      if (!justDragged) return;
      event.stopImmediatePropagation();
      event.preventDefault();
    }, true);
    pill.addEventListener('contextmenu', (event) => {
      event.preventDefault();
      event.stopPropagation();
      savePosition(null);
      scheduleLayout();
    });
  }

  function ensureHost() {
    if (host?.isConnected) return;
    host = document.createElement('multitool-overlay');
    host.setAttribute('style', 'all:initial;position:fixed;top:0;left:0;width:0;height:0;z-index:2147483647;pointer-events:none;');
    shadow = host.attachShadow({mode: 'closed'});
    const style = document.createElement('style');
    style.textContent = STYLE;
    layer = h('div', {class: 'root'});
    shadow.append(style, layer);
    // Keep our clicks and key presses away from page handlers.
    for (const type of ['click', 'dblclick', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'keydown', 'keyup', 'keypress', 'wheel']) {
      shadow.addEventListener(type, (event) => event.stopPropagation());
    }
    placeHost();
  }

  /**
   * The overlay normally lives under <html>. In fullscreen only the
   * fullscreen element's subtree is painted (top layer), so the host moves
   * inside it (e.g. YouTube's #movie_player) and comes back afterwards.
   */
  function fullscreenParent() {
    const element = document.fullscreenElement;
    if (!element) return document.documentElement;
    const tag = element.localName;
    if (tag === 'video' || tag === 'audio' || tag === 'iframe' || tag === 'img' || tag === 'canvas') return null;
    return element;
  }

  function placeHost() {
    if (!host) return;
    const parent = fullscreenParent() || document.documentElement;
    if (host.parentNode !== parent) parent.append(host);
  }

  function anchorRect(media) {
    const rect = media.getBoundingClientRect();
    const player = media.closest?.(PLAYER_SELECTOR);
    if (!player) return {rect, player: null};
    const box = player.getBoundingClientRect();
    const covers = box.width >= rect.width - 2 && box.height >= rect.height - 2;
    const close = box.width * box.height <= Math.max(1, rect.width * rect.height) * 4;
    return covers && close ? {rect: box, player} : {rect, player: null};
  }

  function mediaRect(media) {
    const {rect, player} = anchorRect(media);
    const isVideo = media instanceof HTMLVideoElement;
    const big = isVideo ? rect.width >= 140 && rect.height >= 80 : rect.width >= 120 && rect.height >= 16;
    const onScreen = rect.bottom > 0 && rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth;
    const style = big && onScreen ? getComputedStyle(media) : null;
    const visible = !!style && style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity) > 0.05;
    return {rect, visible, isVideo, player};
  }

  function inside(rect, x, y, margin = 0) {
    return x >= rect.left - margin && x <= rect.right + margin && y >= rect.top - margin && y <= rect.bottom + margin;
  }

  function setExpanded(pill, open) {
    pill.classList.toggle('open', open);
    for (const button of pill.querySelectorAll('button')) button.setAttribute('aria-expanded', String(open));
  }

  let shownHref = location.href;

  function layout() {
    frame = 0;
    if (!enabled) return;
    if (location.href !== shownHref) {
      // Another video without a reload (YouTube): the open menu belongs to the old one.
      shownHref = location.href;
      panel?.close();
    }
    placeHost();
    const fullscreen = document.fullscreenElement;
    const canShowInFullscreen = !!fullscreenParent();
    for (const [media, pill] of pills) {
      if (!media.isConnected) {
        pill.remove();
        pills.delete(media);
        if (panel?.media === media) panel.close();
        continue;
      }
      const {rect, visible, isVideo, player} = mediaRect(media);
      const width = pill.offsetWidth || 64;
      let top;
      let left;
      const custom = drag?.pill === pill && drag.position ? drag.position : savedPosition;
      if ((isVideo || rect.height >= 40) && custom) {
        // Where the user dropped it (kept per site, relative to the player).
        const area = track(rect, width);
        top = Math.min(Math.max(area.top + custom.fy * area.spanY, 0), innerHeight - 26);
        left = Math.min(area.left + custom.fx * area.spanX, innerWidth - width - 4);
      } else if (isVideo && isPreview(media)) {
        // YouTube hover preview: top-left, so its mute / captions buttons stay reachable.
        top = Math.max(rect.top, 0) + 10;
        left = Math.max(rect.left, 0) + 10;
      } else if (isVideo || rect.height >= 40) {
        // Top-right corner of the player, clear of YouTube's top chrome.
        top = Math.max(rect.top, 0) + 12;
        left = Math.min(rect.right, innerWidth) - width - 12;
      } else {
        // Short audio bar: sit just to its right, or above when there is no room.
        const roomRight = rect.right + 8 + width <= innerWidth;
        top = roomRight ? rect.top + (rect.height - 26) / 2 : rect.top - 32;
        left = roomRight ? rect.right + 8 : rect.right - width;
      }
      const pillRect = {left, top, right: left + width, bottom: top + 26};
      const onPill = inside(pillRect, pointer.x, pointer.y, 6);
      const hovered = onPill || inside(rect, pointer.x, pointer.y, 6);
      const open = panel?.media === media;
      // YouTube hides its controls after a while; hide with them (IDM-like),
      // but never while the pointer is on the pill itself.
      const idle = !onPill && !!player?.classList?.contains('ytp-autohide');
      const fsOk = !fullscreen || (canShowInFullscreen && fullscreen.contains(media));
      const dragging = drag?.pill === pill && drag.moved;
      const show = visible && fsOk && (dragging || open || ((hovered || !isVideo) && !idle));
      pill.style.top = `${Math.round(top)}px`;
      pill.style.left = `${Math.round(Math.max(4, left))}px`;
      pill.classList.toggle('show', show);
      for (const button of pill.querySelectorAll('button')) button.tabIndex = show ? 0 : -1;
      if (open && (!visible || !fsOk)) panel.close();
    }
    if (panel) placePanel();
  }

  function scheduleLayout() {
    if (!frame) frame = requestAnimationFrame(layout);
  }

  function attach(media) {
    if (pills.has(media)) return;
    ensureHost();
    const main = h('button', {
      class: 'main',
      type: 'button',
      'aria-label': 'MultiTool seçenekleri',
      'aria-haspopup': 'dialog',
      'aria-expanded': 'false',
      text: 'MT',
    });
    const quick = h(
      'button',
      {
        class: 'quick',
        type: 'button',
        title: 'Bu videoyu MultiTool ile indir',
        'aria-label': 'Bu videoyu MultiTool ile indir',
        'aria-haspopup': 'dialog',
        'aria-expanded': 'false',
      },
      icon('download'),
    );
    const pill = h('div', {class: 'pill'}, main, quick);
    makeDraggable(pill, media);
    main.addEventListener('click', (event) => {
      if (!event.isTrusted) return;
      if (panel?.media === media) panel.close();
      else openPanel(media, pill, 'menu');
    });
    quick.addEventListener('click', (event) => {
      if (!event.isTrusted) return;
      if (panel?.media === media) panel.showView('download');
      else openPanel(media, pill, 'download');
    });
    layer.append(pill);
    pills.set(media, pill);
  }

  function scan() {
    scanTimer = 0;
    if (!enabled) return;
    for (const media of document.querySelectorAll('video, audio')) attach(media);
    scheduleLayout();
  }

  function scheduleScan() {
    if (enabled && !scanTimer) scanTimer = setTimeout(scan, 400);
  }

  const onMutations = (records) => {
    // Our own host moving around (fullscreen) is not a reason to rescan.
    if (records.every((record) => [...record.addedNodes, ...record.removedNodes].every((node) => node === host))) return;
    scheduleScan();
  };

  const onPointer = (event) => {
    pointer = {x: event.clientX, y: event.clientY};
    if (pills.size) scheduleLayout();
  };

  const onOutside = (event) => {
    if (panel && !event.composedPath().includes(host)) panel.close();
  };

  const onKey = (event) => {
    if (event.key === 'Escape' && panel) panel.close();
  };

  const onFullscreen = () => {
    placeHost();
    scheduleLayout();
  };

  function start() {
    if (enabled) return;
    enabled = true;
    observer = new MutationObserver(onMutations);
    observer.observe(document.documentElement, {childList: true, subtree: true});
    for (const type of ['play', 'loadedmetadata', 'loadstart']) document.addEventListener(type, scheduleScan, true);
    addEventListener('scroll', scheduleLayout, {capture: true, passive: true});
    addEventListener('resize', scheduleLayout, {passive: true});
    addEventListener('pointermove', onPointer, {capture: true, passive: true});
    document.addEventListener('pointerdown', onOutside, true);
    document.addEventListener('keydown', onKey, true);
    document.addEventListener('fullscreenchange', onFullscreen);
    layoutTimer = setInterval(() => pills.size && scheduleLayout(), 700);
    scan();
  }

  function stop() {
    if (!enabled) return;
    enabled = false;
    panel?.close();
    observer?.disconnect();
    observer = null;
    for (const type of ['play', 'loadedmetadata', 'loadstart']) document.removeEventListener(type, scheduleScan, true);
    removeEventListener('scroll', scheduleLayout, {capture: true});
    removeEventListener('resize', scheduleLayout);
    removeEventListener('pointermove', onPointer, {capture: true});
    document.removeEventListener('pointerdown', onOutside, true);
    document.removeEventListener('keydown', onKey, true);
    document.removeEventListener('fullscreenchange', onFullscreen);
    clearInterval(layoutTimer);
    clearTimeout(scanTimer);
    scanTimer = 0;
    for (const pill of pills.values()) pill.remove();
    pills.clear();
    host?.remove();
    host = null;
  }

  /* -------------------------------- panel --------------------------------- */

  function placePanel() {
    const pill = pills.get(panel.media);
    if (!pill) return;
    const anchor = pill.getBoundingClientRect();
    const node = panel.node;
    const width = node.offsetWidth || 304;
    const height = node.offsetHeight || 200;
    let left = Math.min(anchor.right - width, innerWidth - width - 8);
    left = Math.max(8, left);
    let top = anchor.bottom + 8;
    if (top + height > innerHeight - 8) top = Math.max(8, anchor.top - height - 8);
    if (top + height > innerHeight - 8) top = Math.max(8, innerHeight - height - 8);
    node.style.left = `${Math.round(left)}px`;
    node.style.top = `${Math.round(top)}px`;
  }

  function openPanel(media, pill, initialView = 'menu') {
    panel?.close();
    const probes = new Map(); // url → Promise<probe reply>
    let candidates = [];
    let sourcesReady = false;
    let info = {modelLabel: '', defaults: {}};
    let kind = 'video';
    let kindChosen = false;
    let probeState = 'idle'; // idle | loading | ready | error

    const status = h('div', {class: 'status', role: 'status', 'aria-live': 'polite'});
    const setStatus = (text, tone = '', {busy = false, action = null} = {}) => {
      status.className = `status${tone ? ` ${tone}` : ''}`;
      const children = [...(busy ? [h('span', {class: 'spinner'})] : []), text || ''];
      if (action) {
        children.push(h('button', {class: 'link', type: 'button', text: action.label, onclick: action.run}));
      }
      status.replaceChildren(...children);
    };

    // Source picker (only shown with more than one candidate).
    const sourceSelect = h('select', {'aria-label': 'Kaynak'});
    const sourceField = h('label', {class: 'field', hidden: true}, h('span', {class: 'label', text: 'Kaynak'}), sourceSelect);

    // Menu view.
    const transcribeLabel = h('span', {text: 'Yazıya dönüştür'});
    const transcribeButton = h('button', {class: 'btn', type: 'button'}, icon('text'), transcribeLabel);
    const downloadButton = h('button', {class: 'btn', type: 'button'}, icon('download'), h('span', {text: 'İndir'}));
    const menuView = h('div', {class: 'actions'}, transcribeButton, downloadButton);

    // Download view.
    const videoTab = h('button', {type: 'button', 'aria-pressed': 'true', text: 'Video'});
    const audioTab = h('button', {type: 'button', 'aria-pressed': 'false', text: 'Ses'});
    const kindGroup = h('div', {class: 'segmented', role: 'group', 'aria-label': 'Tür'}, videoTab, audioTab);
    const qualitySelect = h('select', {'aria-label': 'Kalite'});
    const formatSelect = h('select', {'aria-label': 'Kapsayıcı'});
    const qualityField = h('label', {class: 'field'}, h('span', {class: 'label', text: 'Kalite'}), qualitySelect);
    const formatField = h('label', {class: 'field'}, h('span', {class: 'label', text: 'Biçim'}), formatSelect);
    const audioText = h('span', {text: 'En iyi ses · özgün kalite'});
    const audioNote = h('div', {class: 'note', hidden: true}, icon('audio'), audioText);
    const meta = h('div', {class: 'meta', hidden: true});
    const startButton = h('button', {class: 'btn primary', type: 'button'}, icon('download'), h('span', {text: 'İndir'}));
    const backButton = h('button', {class: 'back', type: 'button'}, icon('back'), 'Geri');
    const downloadView = h(
      'div',
      {hidden: true},
      backButton,
      kindGroup,
      meta,
      qualityField,
      formatField,
      audioNote,
      startButton,
    );

    const closeButton = h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Kapat'}, icon('close'));
    const node = h(
      'div',
      {class: 'panel', role: 'dialog', 'aria-label': 'MultiTool'},
      h('div', {class: 'head'}, h('div', {class: 'logo', text: 'MT'}), h('div', {class: 'title', text: 'MultiTool'}), closeButton),
      sourceField,
      menuView,
      downloadView,
      status,
    );

    const current = () => sourceSelect.value || candidates[0]?.url || '';
    let lastProbe = null;

    function renderQuality() {
      const reply = lastProbe;
      const direct = !!reply?.probe?.direct;
      kindGroup.hidden = direct;
      videoTab.setAttribute('aria-pressed', String(kind === 'video'));
      audioTab.setAttribute('aria-pressed', String(kind === 'audio'));
      const isVideo = kind === 'video' && !direct;
      qualityField.hidden = !isVideo;
      formatField.hidden = !isVideo;
      audioNote.hidden = direct || kind !== 'audio';
      audioText.textContent = reply?.audioLabel || 'En iyi ses · özgün kalite';

      if (isVideo) {
        if (probeState === 'loading') {
          fillSelect(qualitySelect, [['', 'Kaliteler alınıyor…']]);
          qualitySelect.disabled = true;
        } else {
          const options = reply?.videoOptions?.length ? reply.videoOptions : [{value: 0, label: 'En iyi'}];
          const previous = qualitySelect.value;
          fillSelect(qualitySelect, options.map((option) => [option.value, option.label]), previous);
          qualitySelect.disabled = false;
        }
        fillSelect(formatSelect, VIDEO_FORMATS, formatSelect.value || info.defaults?.video_format || 'mp4');
      }

      const probe = reply?.probe;
      const parts = [];
      if (direct) {
        parts.push('Doğrudan dosya', probe.filename || '', formatBytes(probe.filesize));
      } else if (probe) {
        parts.push(probe.title || '', formatDuration(probe.duration));
      }
      const text = parts.filter(Boolean).join(' · ');
      meta.textContent = text;
      meta.hidden = !text;
      placePanel();
    }

    function loadProbe({force = false} = {}) {
      const url = current();
      if (!url) {
        if (sourcesReady) {
          setStatus('Bu medya için kullanılabilir bir adres bulunamadı. Oynatmayı başlatıp tekrar deneyin.', 'error');
        } else {
          probeState = 'loading';
          renderQuality();
          setStatus('Kaliteler alınıyor…', '', {busy: true});
        }
        return;
      }
      if (force) probes.delete(url);
      if (!probes.has(url)) probes.set(url, send({type: 'mt:probe', url}));
      lastProbe = null;
      probeState = 'loading';
      renderQuality();
      setStatus('Kaliteler alınıyor…', '', {busy: true});
      probes.get(url).then(
        (reply) => {
          if (current() !== url || !panel || panel.node !== node) return;
          lastProbe = reply;
          probeState = 'ready';
          renderQuality();
          setStatus(reply?.probe?.source_note || '');
        },
        (error) => {
          if (current() !== url || !panel || panel.node !== node) return;
          probes.delete(url);
          probeState = 'error';
          renderQuality();
          setStatus(`Kaliteler alınamadı: ${error.message} En iyi kalitede yine de indirebilirsiniz.`, 'error', {
            action: {label: 'Tekrar dene', run: () => loadProbe({force: true})},
          });
        },
      );
    }

    function showView(view) {
      menuView.hidden = view !== 'menu';
      downloadView.hidden = view !== 'download';
      if (view === 'download') {
        if (probeState === 'ready' || probeState === 'loading') renderQuality();
        else loadProbe();
      } else {
        setStatus('');
      }
      placePanel();
    }

    async function transcribe() {
      const url = current();
      if (!url) return setStatus('Bu medya için kullanılabilir bir adres bulunamadı.', 'error');
      transcribeButton.disabled = true;
      setStatus('MultiTool’a gönderiliyor…', '', {busy: true});
      try {
        const reply = await send({type: 'mt:transcribe', url, title: document.title});
        const used = reply.settings_used?.model ? labelFor(reply.settings_used.model) : info.modelLabel;
        setStatus(`Gönderildi${used ? ` · ${used}` : ''}. MultiTool açılıyor.`, 'ok');
      } catch (error) {
        setStatus(error.message, 'error');
      } finally {
        transcribeButton.disabled = false;
      }
    }

    async function startDownload() {
      const url = current();
      if (!url) return setStatus('Bu medya için kullanılabilir bir adres bulunamadı.', 'error');
      const probe = lastProbe?.probe;
      const message = {type: 'mt:download', url, mode: 'media'};
      if (probe?.direct) {
        message.mode = 'file';
        message.filename = probe.filename || '';
      } else if (kind === 'audio') {
        // No format/quality choice for audio: best original stream.
        message.media = {kind: 'audio', audio_format: 'auto', format_id: ''};
      } else {
        message.media = {
          kind: 'video',
          video_format: formatSelect.value || 'mp4',
          video_height: Number(qualitySelect.value) || 0,
          format_id: '',
        };
      }
      startButton.disabled = true;
      setStatus('İndirme başlatılıyor…', '', {busy: true});
      try {
        const reply = await send(message);
        const name = reply.download?.filename;
        if (reply.duplicate || reply.download?.duplicate) {
          setStatus(`Bu dosya zaten indiriliyor${name ? `: ${name}` : '.'}`, 'ok');
        } else {
          setStatus(name ? `İndirme başladı: ${name}` : 'İndirme MultiTool’a eklendi.', 'ok');
        }
      } catch (error) {
        setStatus(error.message, 'error');
      } finally {
        startButton.disabled = false;
      }
    }

    const chooseKind = (value) => {
      kind = value;
      kindChosen = true;
      renderQuality();
    };

    transcribeButton.addEventListener('click', (event) => event.isTrusted && transcribe());
    downloadButton.addEventListener('click', (event) => event.isTrusted && showView('download'));
    backButton.addEventListener('click', () => showView('menu'));
    startButton.addEventListener('click', (event) => event.isTrusted && startDownload());
    closeButton.addEventListener('click', () => panel?.close());
    videoTab.addEventListener('click', () => chooseKind('video'));
    audioTab.addEventListener('click', () => chooseKind('audio'));
    sourceSelect.addEventListener('change', () => {
      probeState = 'idle';
      if (!downloadView.hidden) loadProbe();
    });

    layer.append(node);
    setExpanded(pill, true);
    panel = {
      media,
      node,
      showView,
      close() {
        node.remove();
        setExpanded(pill, false);
        if (panel?.node === node) panel = null;
        scheduleLayout();
      },
    };
    showView(initialView === 'download' ? 'download' : 'menu');
    (initialView === 'download' ? startButton : transcribeButton).focus({preventScroll: true});

    // Model label and default media kind from the app's last-used settings.
    send({type: 'mt:overlay-info'})
      .then((reply) => {
        info = reply || info;
        if (!kindChosen) kind = info.defaults?.media_kind === 'audio' ? 'audio' : 'video';
        transcribeLabel.textContent = info.modelLabel ? `Yazıya dönüştür · ${info.modelLabel}` : 'Yazıya dönüştür';
        if (!downloadView.hidden) renderQuality();
      })
      .catch(() => {});

    // Candidate sources: DOM + performance entries + network (background).
    const found = discover(media);
    send({type: 'mt:sources', dom: found.dom, perf: found.perf})
      .then((reply) => {
        sourcesReady = true;
        candidates = Array.isArray(reply.candidates) ? reply.candidates : [];
        fillSelect(sourceSelect, candidates.map((item) => [item.url, item.label || item.url]));
        sourceField.hidden = candidates.length < 2;
        if (!candidates.length) {
          probeState = 'error';
          if (!downloadView.hidden) renderQuality();
          setStatus('Bu medya için kullanılabilir bir adres bulunamadı. Oynatmayı başlatıp tekrar deneyin.', 'error');
        } else if (!downloadView.hidden) {
          loadProbe();
        }
        placePanel();
      })
      .catch((error) => {
        sourcesReady = true;
        setStatus(error.message, 'error');
      });
  }

  /* ------------------------------ enablement ------------------------------ */

  function apply(value) {
    if (value === false) stop();
    else start();
  }

  try {
    chrome.storage.local.get('overlayEnabled').then(
      (stored) => apply(stored?.overlayEnabled),
      () => apply(true),
    );
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === 'local' && 'overlayEnabled' in changes) apply(changes.overlayEnabled.newValue);
    });
  } catch {
    apply(true);
  }
})();
