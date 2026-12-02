/*
 * MultiTool on YouTube channels and playlists — isolated world, top frame only.
 *
 * A pill on the channel header (Ana sayfa / Videolar / Shorts / Canlı / Oynatma listeleri),
 * on a playlist page and on the playlist panel of a watch page. One click on Video, Ses or
 * Transkript downloads everything of the section that is open. The app reads the list and
 * asks for the folder; nothing is downloaded before a folder is chosen.
 * The per-video button (content.js) is independent of this file.
 */
(() => {
  'use strict';

  if (globalThis.__multitoolLists || window.top !== window) return;
  globalThis.__multitoolLists = true;

  const SECTIONS = [
    ['all', 'Kanalın tümü'],
    ['videos', 'Uzun videolar'],
    ['shorts', 'Shorts'],
    ['streams', 'Canlı yayınlar'],
    ['playlists', 'Oynatma listeleri'],
  ];
  const PILL_LABELS = {
    all: 'Kanalın tümünü indir',
    videos: 'Videoların tümünü indir',
    shorts: 'Shorts’ların tümünü indir',
    streams: 'Canlı yayınların tümünü indir',
    playlists: 'Listelerin tümünü indir',
    playlist: 'Listenin tümünü indir',
  };
  const QUALITIES = [
    [0, 'En iyi'], [4320, '4320p · 8K'], [2160, '2160p · 4K'], [1440, '1440p · 2K'], [1080, '1080p · Full HD'],
    [720, '720p · HD'], [480, '480p'], [360, '360p'],
  ];
  const OUTPUTS = [['video', 'Video'], ['audio', 'Ses'], ['transcript', 'Transkript']];
  const CHANNEL = /^\/(?:@[^/]+|channel\/[^/]+|c\/[^/]+|user\/[^/]+)(?:\/([^/]+))?/;
  const TABS = {videos: 'videos', shorts: 'shorts', streams: 'streams', live: 'streams',
    playlists: 'playlists', releases: 'playlists', podcasts: 'playlists'};
  const ANCHORS = {
    channel: 'yt-page-header-renderer, ytd-tabbed-page-header #page-header, ytd-c4-tabbed-header-renderer',
    playlist: 'ytd-playlist-header-renderer, yt-page-header-renderer',
    watch: 'ytd-playlist-panel-renderer',
  };
  const BUSY = new Set(['folder', 'listing', 'queueing']);
  const MASTHEAD = 64;

  const STYLE = `
    :host { all: initial; }
    *, *::before, *::after { box-sizing: border-box; }
    .root { --surface: #171a21; --surface-2: #1e222b; --border: #2a2f3a; --text: #e8eaf0; --muted: #9aa3b2;
      --accent: linear-gradient(135deg, #6d5dfc, #22d3ee); color: var(--text);
      font: 13px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, "Noto Sans", sans-serif; }
    button, select { font: inherit; }
    .pill { position: fixed; pointer-events: auto; height: 32px; padding: 0 14px 0 12px; border: 0; border-radius: 999px;
      display: inline-flex; align-items: center; gap: 8px; background: var(--accent); color: #fff; cursor: pointer;
      font-weight: 700; font-size: 12.5px; white-space: nowrap;
      box-shadow: 0 4px 16px rgba(0,0,0,.38), inset 0 0 0 1px rgba(255,255,255,.22); }
    .pill b { font-weight: 800; letter-spacing: .06em; }
    .pill:hover { filter: brightness(1.08); }
    .panel { position: fixed; pointer-events: auto; width: 312px; padding: 12px; background: var(--surface);
      border: 1px solid var(--border); border-radius: 14px; box-shadow: 0 20px 50px rgba(0,0,0,.55); }
    .head { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; font-weight: 650; }
    .head span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .close { border: 0; background: none; color: var(--muted); cursor: pointer; width: 26px; height: 26px; border-radius: 8px; font-size: 16px; }
    .close:hover { background: var(--surface-2); color: var(--text); }
    label { display: grid; gap: 4px; margin-bottom: 10px; color: var(--muted); font-size: 11.5px; font-weight: 600; }
    select { width: 100%; background: var(--surface-2); color: var(--text); border: 1px solid var(--border); border-radius: 9px; padding: 7px 10px; font-size: 13px; }
    .outputs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
    .outputs button { padding: 10px 0; border: 1px solid var(--border); border-radius: 10px; background: var(--surface-2);
      color: var(--text); font-weight: 650; cursor: pointer; }
    .outputs button:first-child { background: var(--accent); border-color: transparent; color: #fff; }
    .outputs button:hover:enabled { filter: brightness(1.15); }
    .outputs button:disabled { opacity: .5; cursor: progress; }
    button:focus-visible, select:focus-visible { outline: 2px solid #22d3ee; outline-offset: 2px; }
    .status { margin-top: 10px; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
    .status:empty { display: none; }
    .status.ok { color: #34d399; } .status.error { color: #f87171; }
    [hidden] { display: none !important; }
  `;

  /** {kind, tab, id} of the page that is open, or null. */
  function pageOf(href) {
    const url = new URL(href);
    const list = url.searchParams.get('list') || '';
    // Endless mixes (RD…) and private lists (Daha sonra izle, Beğenilenler) cannot be read.
    const usable = /^[A-Za-z0-9_-]{2,64}$/.test(list) && !/^(RD|WL$|LL$)/.test(list);
    if (url.pathname === '/playlist') return usable ? {kind: 'playlist', tab: 'all', id: list} : null;
    if (url.pathname === '/watch') return usable ? {kind: 'watch', tab: 'all', id: list} : null;
    const match = CHANNEL.exec(url.pathname);
    if (!match) return null;
    return {kind: 'channel', tab: TABS[match[1]] || 'all', id: url.pathname.split('/').slice(1, match[0].startsWith('/@') ? 2 : 3).join('/')};
  }

  async function send(message) {
    let reply;
    try {
      if (!chrome.runtime?.id) throw new Error('Extension context invalidated.');
      reply = await chrome.runtime.sendMessage({...message, href: location.href});
    } catch (error) {
      if (/context invalidated/i.test(error?.message || '')) throw new Error('Uzantı yenilendi. Bu sayfayı bir kez yenileyin (F5).');
      throw error;
    }
    if (!reply) throw new Error('MultiTool uzantısı yanıt vermedi.');
    if (reply.error) throw new Error(reply.error);
    return reply;
  }

  function h(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else node.setAttribute(key, String(value));
    }
    node.append(...children);
    return node;
  }

  const host = document.createElement('multitool-lists');
  host.setAttribute('style', 'all:initial;position:fixed;top:0;left:0;width:0;height:0;z-index:2147483646;pointer-events:none;');
  const shadow = host.attachShadow({mode: 'closed'});
  const style = h('style', {text: STYLE});
  const layer = h('div', {class: 'root'});
  shadow.append(style, layer);
  for (const type of ['click', 'dblclick', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'keydown', 'keyup', 'keypress', 'wheel']) {
    shadow.addEventListener(type, (event) => event.stopPropagation());
  }

  const pillText = h('span');
  const pill = h('button', {class: 'pill', type: 'button', 'aria-haspopup': 'dialog'}, h('b', {text: 'MT'}), pillText);
  pill.hidden = true;
  layer.append(pill);

  let enabled = false;
  let page = null;
  let pageKey = '';
  let panel = null;
  let timer = 0;
  let frame = 0;

  function anchor() {
    for (const node of document.querySelectorAll(ANCHORS[page.kind])) {
      const rect = node.getBoundingClientRect();
      if (rect.width > 60 && rect.height > 20) return rect;
    }
    return null;
  }

  function layout() {
    frame = 0;
    if (!enabled || !page || document.fullscreenElement) {
      pill.hidden = true;
      return;
    }
    const rect = anchor();
    if (page.kind === 'watch' && !rect) {     // no visible list on this watch page
      pill.hidden = true;
      closePanel();
      return;
    }
    pill.hidden = false;
    const width = pill.offsetWidth;
    let left = innerWidth - width - 24;
    let top = MASTHEAD + 8;
    if (rect && rect.bottom > MASTHEAD + 40 && rect.top < innerHeight - 40) {
      left = Math.min(rect.right, innerWidth) - width - 12;
      // Above the list panel of a watch page, inside a channel / playlist header.
      top = page.kind === 'watch' ? rect.top - 38 : rect.top + 12;
      if (page.kind === 'watch' && top < MASTHEAD) top = rect.top + 6;
    }
    pill.style.left = `${Math.round(Math.max(8, left))}px`;
    pill.style.top = `${Math.round(Math.max(page.kind === 'watch' ? 8 : MASTHEAD, top))}px`;
    if (panel) {
      const box = pill.getBoundingClientRect();
      const tall = panel.node.offsetHeight;
      const below = box.bottom + 8;
      panel.node.style.left = `${Math.round(Math.max(8, Math.min(box.right - 312, innerWidth - 320)))}px`;
      panel.node.style.top = `${Math.round(Math.max(8, Math.min(below, innerHeight - tall - 8)))}px`;
    }
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(layout);
  }

  function closePanel() {
    panel?.node.remove();
    panel = null;
  }

  function check() {
    const next = enabled ? pageOf(location.href) : null;
    const key = next ? `${next.kind}:${next.id}:${next.tab}` : '';
    if (key !== pageKey) {
      pageKey = key;
      page = next;
      closePanel();
      if (page) pillText.textContent = PILL_LABELS[page.kind === 'channel' ? page.tab : 'playlist'];
    }
    if (page && !host.isConnected) document.documentElement.append(host);
    schedule();
  }

  function openPanel() {
    const opened = page;
    const channel = opened.kind === 'channel';
    const status = h('div', {class: 'status', role: 'status', 'aria-live': 'polite'});
    const section = h('select', {'aria-label': 'Bölüm'}, ...SECTIONS.map(([value, text]) => h('option', {value, text})));
    section.value = opened.tab;
    const quality = h('select', {'aria-label': 'Video kalitesi'}, ...QUALITIES.map(([value, text]) => h('option', {value, text})));
    const buttons = OUTPUTS.map(([value, text]) => h('button', {type: 'button', 'data-output': value, text}));
    const close = h('button', {class: 'close', type: 'button', 'aria-label': 'Kapat', text: '×'});
    const sectionField = h('label', {}, 'Ne indirilsin?', section);
    sectionField.hidden = !channel;
    const node = h('div', {class: 'panel', role: 'dialog', 'aria-label': 'MultiTool'},
      h('div', {class: 'head'}, h('span', {text: channel ? 'Kanaldaki tüm videolar' : 'Listedeki tüm videolar'}), close),
      sectionField, h('label', {}, 'Video kalitesi', quality), h('div', {class: 'outputs'}, ...buttons), status);
    layer.append(node);
    const mine = {node};
    panel = mine;
    const say = (text, tone = '') => {
      status.textContent = text;
      status.className = `status ${tone}`.trim();
      schedule();
    };
    const lock = (busy) => buttons.forEach((button) => (button.disabled = busy));

    async function run(output) {
      lock(true);
      say('MultiTool’a gönderiliyor…');
      try {
        let job = await send({type: 'mt:list-start', tab: channel ? section.value : 'all', output, height: Number(quality.value) || 0});
        while (panel === mine && BUSY.has(job.status)) {
          say([job.title, job.count ? `${job.count} ${section.value === 'playlists' && channel ? 'liste' : 'video'}` : '', job.message].filter(Boolean).join(' · '));
          await new Promise((resolve) => setTimeout(resolve, 900));
          if (panel === mine) job = await send({type: 'mt:list-status', id: job.id});
        }
        if (panel === mine) say(job.message, job.status === 'done' ? 'ok' : job.status === 'failed' ? 'error' : '');
      } catch (error) {
        say(error.message, 'error');
      } finally {
        lock(false);
      }
    }

    for (const button of buttons) {
      button.addEventListener('click', (event) => event.isTrusted && run(button.dataset.output));
    }
    close.addEventListener('click', closePanel);
    send({type: 'mt:overlay-info'}).then((info) => {
      const height = String(info.defaults?.video_height || 0);
      if (QUALITIES.some(([value]) => String(value) === height)) quality.value = height;
    }, () => {});
    schedule();
  }

  pill.addEventListener('click', (event) => {
    if (!event.isTrusted) return;
    if (panel) closePanel();
    else if (page) openPanel();
    schedule();
  });
  document.addEventListener('pointerdown', (event) => {
    if (panel && !event.composedPath().includes(host)) closePanel();
  }, true);
  document.addEventListener('keydown', (event) => event.key === 'Escape' && closePanel(), true);
  addEventListener('scroll', schedule, {capture: true, passive: true});
  addEventListener('resize', schedule, {passive: true});
  document.addEventListener('yt-navigate-finish', check);
  document.addEventListener('fullscreenchange', schedule);

  function apply(value) {
    enabled = value !== false;
    clearInterval(timer);
    if (enabled) timer = setInterval(check, 600);
    else closePanel();
    check();
  }

  // Same switch as the per-video button ("Medya düğmesi" in the popup).
  try {
    chrome.storage.local.get('overlayEnabled').then((stored) => apply(stored?.overlayEnabled), () => apply(true));
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === 'local' && 'overlayEnabled' in changes) apply(changes.overlayEnabled.newValue);
    });
  } catch {
    apply(true);
  }
})();
