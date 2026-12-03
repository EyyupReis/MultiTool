/*
 * MultiTool on YouTube channels and playlists — isolated world, top frame only.
 *
 * A pill left of YouTube's search box on channels (Ana sayfa / Videolar / Shorts / Oynatma
 * listeleri), on a playlist page and on the playlist panel of a watch page. It can be dragged
 * anywhere (right click: back), and stays below YouTube's own menus. One click on Video, Ses or
 * Transkript downloads everything of the section that is open. The panel first shows how many
 * videos there are and about how many gigabytes they take; after starting it shows the progress
 * (so does the pill). The app shows its "how many, how large, how long, where to" window first;
 * nothing is downloaded before that is confirmed.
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
    ['playlists', 'Oynatma listeleri'],
  ];
  const PILL_LABELS = {
    all: 'Kanalın tümünü indir',
    videos: 'Videoların tümünü indir',
    shorts: 'Shorts’ların tümünü indir',
    playlists: 'Listelerin tümünü indir',
    playlist: 'Listenin tümünü indir',
    mix: 'Mix’in tümünü indir',
  };
  const QUALITIES = [
    [0, 'En iyi'], [4320, '4320p · 8K'], [2160, '2160p · 4K'], [1440, '1440p · 2K'], [1080, '1080p · Full HD'],
    [720, '720p · HD'], [480, '480p'], [360, '360p'],
  ];
  const OUTPUTS = [['video', 'Video'], ['audio', 'Ses'], ['transcript', 'Transkript']];
  const CHANNEL = /^\/(?:@[^/]+|channel\/[^/]+|c\/[^/]+|user\/[^/]+)(?:\/([^/]+))?/;
  const TABS = {videos: 'videos', shorts: 'shorts',
    playlists: 'playlists', releases: 'playlists', podcasts: 'playlists'};
  const ANCHORS = {
    channel: 'yt-page-header-renderer, ytd-tabbed-page-header #page-header, ytd-c4-tabbed-header-renderer',
    playlist: 'ytd-playlist-header-renderer, yt-page-header-renderer',
    watch: 'ytd-playlist-panel-renderer',
  };
  const COUNTS = [10, 25, 50, 100, 500];
  const MIX_LIMIT = 200;        // a mix never ends (same as ytinfo.MIX_LIMIT)
  const BUSY = new Set(['folder', 'listing', 'queueing', 'confirm']);
  const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];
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
    .pill { touch-action: none; }
    .pill.dragging { cursor: grabbing; box-shadow: 0 10px 28px rgba(0,0,0,.5), inset 0 0 0 1px rgba(255,255,255,.4); }
    .pill.compact span { display: none; }
    .pill.compact { padding: 0 12px; }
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
    .outputs button { display: grid; gap: 1px; padding: 8px 2px; line-height: 1.25; }
    .outputs small { font-size: 10.5px; font-weight: 500; opacity: .85; white-space: nowrap; }
    .outputs small:empty { display: none; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .info { margin-bottom: 10px; padding: 8px 10px; border-radius: 10px; background: var(--surface-2); font-size: 12px; color: var(--muted); }
    .info b { color: var(--text); font-size: 13.5px; }
    .info .warn { color: #fbbf24; }
    .info.loading::before { content: ""; display: inline-block; width: 11px; height: 11px; margin-right: 8px; border-radius: 50%; vertical-align: -1px;
      border: 2px solid var(--border); border-top-color: #22d3ee; animation: spin .8s linear infinite; }
    @keyframes spin { to { transform: rotate(360deg); } }
    .progress { margin-top: 10px; }
    .track { height: 8px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
    .fill { height: 100%; width: 0; background: var(--accent); transition: width .4s; }
    .numbers { display: flex; justify-content: space-between; gap: 8px; margin-top: 5px; font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; }
    .actions { display: flex; gap: 8px; margin-top: 8px; }
    .actions button { flex: 1; padding: 6px 0; border: 1px solid var(--border); border-radius: 9px; background: var(--surface-2); color: var(--text); font-weight: 600; font-size: 12px; cursor: pointer; }
    .actions button:disabled { opacity: .5; }
    @media (prefers-reduced-motion: reduce) { .info.loading::before { animation: none; } .fill { transition: none; } }
    .status { margin-top: 10px; font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
    .status:empty { display: none; }
    .status.ok { color: #34d399; } .status.error { color: #f87171; }
    [hidden] { display: none !important; }
  `;

  function bytes(value) {
    let number = Math.max(0, Number(value) || 0);
    let unit = 0;
    while (number >= 1024 && unit < UNITS.length - 1) { number /= 1024; unit += 1; }
    return `${number.toLocaleString('tr-TR', {maximumFractionDigits: number < 10 && unit > 1 ? 1 : 0})} ${UNITS[unit]}`;
  }

  /** "≈ 1–2,4 GB" */
  function range(sizes) {
    if (!sizes || !(sizes[1] > 0)) return '';
    const [low, high] = sizes.map(bytes);
    if (low === high) return `≈ ${high}`;
    const [a, unit] = low.split(' ');
    return high.endsWith(` ${unit}`) ? `≈ ${a}–${high}` : `≈ ${low}–${high}`;
  }

  function duration(seconds) {
    const minutes = Math.round((Number(seconds) || 0) / 60);
    if (minutes < 1) return '';
    return minutes < 60 ? `${minutes} dk` : `${Math.floor(minutes / 60)} sa${minutes % 60 ? ` ${minutes % 60} dk` : ''}`;
  }

  /** {kind, tab, id} of the page that is open, or null. */
  function pageOf(href) {
    const url = new URL(href);
    const list = url.searchParams.get('list') || '';
    // Private lists (Daha sonra izle, Beğenilenler) cannot be read; a mix (RD…) only from a video.
    const valid = /^[A-Za-z0-9_-]{2,64}$/.test(list) && !/^(WL|LL)$/.test(list);
    const mix = valid && list.startsWith('RD');
    const usable = valid && !mix;
    if (url.pathname === '/watch' && mix) return {kind: 'watch', tab: 'all', id: list, mix: true};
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
  host.setAttribute('style', 'all:initial;position:fixed;top:0;left:0;width:0;height:0;z-index:2100;pointer-events:none;');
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

  const visible = (selector) => {
    for (const node of document.querySelectorAll(selector)) {
      const rect = node.getBoundingClientRect();
      if (rect.width > 20 && rect.height > 10) return rect;
    }
    return null;
  };

  /** Between YouTube's logo and its search box. */
  function headerPlace(width) {
    const search = visible('ytd-masthead yt-searchbox, ytd-masthead ytd-searchbox, ytd-masthead #search-form, ytd-masthead #center');
    const logo = visible('ytd-masthead ytd-topbar-logo-renderer, ytd-masthead #logo');
    if (!search || search.top > 60 || search.bottom < 0) return null;
    const left = search.left - width - 16;
    return left >= (logo ? logo.right + 28 : 150) ? {left, top: search.top + (search.height - 32) / 2} : null;
  }

  /** Where the pill stands when nobody moved it; null = nowhere on this page. */
  function defaultPlace() {
    if (page.kind === 'channel') {
      for (const compact of [false, true]) {
        pill.classList.toggle('compact', compact);
        const place = headerPlace(pill.offsetWidth);
        if (place) return place;
      }
      pill.classList.remove('compact');
    }
    const width = pill.offsetWidth;
    const rect = anchor();
    if (page.kind === 'watch') {
      if (!rect || rect.bottom < MASTHEAD + 40) return null;      // no list, or scrolled away
      const top = rect.top - 40;
      // No room above (the panel touches the header): across its top edge, its title stays readable.
      return {left: Math.min(rect.right, innerWidth) - width - 12, top: top < MASTHEAD ? Math.max(48, rect.top - 18) : top};
    }
    if (rect && rect.bottom > MASTHEAD + 40 && rect.top < innerHeight - 40) {
      return {left: Math.min(rect.right, innerWidth) - width - 12, top: Math.max(MASTHEAD, rect.top + 12)};
    }
    return {left: innerWidth - width - 24, top: MASTHEAD + 8};
  }

  function layout() {
    frame = 0;
    if (!enabled || !page || document.fullscreenElement) {
      pill.hidden = true;
      return;
    }
    pill.hidden = false;
    const base = defaultPlace();
    if (!base) {
      pill.hidden = true;
      closePanel();
      return;
    }
    const moved = drag?.place || places[page.kind] || {dx: 0, dy: 0};
    pill.style.left = `${Math.round(Math.max(4, Math.min(document.documentElement.clientWidth - pill.offsetWidth - 4, base.left + moved.dx)))}px`;
    pill.style.top = `${Math.round(Math.max(4, Math.min(innerHeight - 36, base.top + moved.dy)))}px`;
    if (panel) {
      const box = pill.getBoundingClientRect();
      const tall = panel.node.offsetHeight;
      const below = box.bottom + 8;
      const top = below + tall <= innerHeight - 8 ? below : box.top - tall - 8;
      panel.node.style.left = `${Math.round(Math.max(8, Math.min(box.right - 312, document.documentElement.clientWidth - 320)))}px`;
      panel.node.style.top = `${Math.round(Math.max(8, Math.min(top, innerHeight - tall - 8)))}px`;
    }
  }

  /* Dragging: kept as a distance from the default place, per kind of page. */
  const PLACES_KEY = 'listPillPlaces';
  let places = {};
  let drag = null;            // {x, y, start: {dx, dy}, place}
  let justDragged = false;
  try {
    chrome.storage.local.get(PLACES_KEY).then((stored) => {
      for (const [kind, place] of Object.entries(stored?.[PLACES_KEY] || {})) {
        if (Number.isFinite(place?.dx) && Number.isFinite(place?.dy)) places[kind] = {dx: place.dx, dy: place.dy};
      }
      schedule();
    }, () => {});
  } catch { /* default places */ }
  function savePlaces() {
    try { chrome.storage.local.set({[PLACES_KEY]: places}); } catch { /* best effort */ }
  }
  pill.title = 'Sürükleyerek taşı · sağ tık: varsayılan yere döndür';
  const onMove = (event) => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (!drag.place && Math.hypot(dx, dy) < 5) return;
    if (!drag.place) {
      try { pill.setPointerCapture(event.pointerId); } catch { /* not capturable */ }
      pill.classList.add('dragging');
      closePanel();
    }
    drag.place = {dx: drag.start.dx + dx, dy: drag.start.dy + dy};
    schedule();
  };
  const onDrop = () => {
    removeEventListener('pointermove', onMove, true);
    removeEventListener('pointerup', onDrop, true);
    removeEventListener('pointercancel', onDrop, true);
    if (drag?.place && page) {
      // What is seen counts: not a distance beyond the edge of the window.
      const base = defaultPlace();
      if (base) places[page.kind] = {dx: parseFloat(pill.style.left) - base.left, dy: parseFloat(pill.style.top) - base.top};
      savePlaces();
      justDragged = true;
      setTimeout(() => (justDragged = false), 0);
    }
    drag = null;
    pill.classList.remove('dragging');
    schedule();
  };
  pill.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || !event.isTrusted || !page) return;
    const base = defaultPlace();
    if (!base) return;
    drag = {x: event.clientX, y: event.clientY, place: null,
      start: {dx: parseFloat(pill.style.left) - base.left, dy: parseFloat(pill.style.top) - base.top}};
    addEventListener('pointermove', onMove, true);
    addEventListener('pointerup', onDrop, true);
    addEventListener('pointercancel', onDrop, true);
  });
  pill.addEventListener('contextmenu', (event) => {
    event.preventDefault();
    if (page) delete places[page.kind];
    savePlaces();
    schedule();
  });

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
      renderPill();
    }
    if (page && !host.isConnected) document.documentElement.append(host);
    schedule();
  }

  /* ------------------------------- running list ------------------------------- */

  // The list started on this page: followed until it is finished, also with a closed panel.
  let running = null;

  function pillLabel() {
    if (!page) return '';
    const progress = running?.key === pageKey ? running.job?.progress : null;
    if (progress && (progress.status === 'active' || progress.status === 'paused')) {
      return `${progress.counts.completed}/${progress.total - progress.counts.cancelled} · %${Math.floor(progress.percent)}`;
    }
    if (running?.key === pageKey && running.job?.status === 'confirm') return 'Onayını bekliyor';
    if (running?.key === pageKey && running.job && BUSY.has(running.job.status)) return 'Hazırlanıyor…';
    return PILL_LABELS[page.kind === 'channel' ? page.tab : page.mix ? 'mix' : 'playlist'];
  }

  function renderPill() {
    const text = pillLabel();
    if (pillText.textContent !== text) {
      pillText.textContent = text;
      schedule();
    }
  }

  const finished = (job) => !BUSY.has(job.status) && (!job.progress || !['active', 'paused'].includes(job.progress.status));

  async function follow(job, key) {
    const mine = {key, job};
    running = mine;
    let failures = 0;
    while (running === mine) {
      renderPill();
      panel?.show?.(mine.job);
      if (finished(mine.job)) return;
      await new Promise((resolve) => setTimeout(resolve, BUSY.has(mine.job.status) ? 900 : document.hidden ? 5000 : 1800));
      try {
        mine.job = await send({type: 'mt:list-status', id: mine.job.id});
        failures = 0;
      } catch (error) {
        failures += 1;
        if (failures >= 5) {                // the app was closed: the window / app shows the rest
          if (running === mine) running = null;
          renderPill();
          panel?.lost?.(error);
          return;
        }
      }
    }
  }

  function openPanel() {
    const opened = page;
    const openedKey = pageKey;
    const channel = opened.kind === 'channel';
    const status = h('div', {class: 'status', role: 'status', 'aria-live': 'polite'});
    const section = h('select', {'aria-label': 'Bölüm'}, ...SECTIONS.map(([value, text]) => h('option', {value, text})));
    section.value = opened.tab;
    const quality = h('select', {'aria-label': 'Video kalitesi'}, ...QUALITIES.map(([value, text]) => h('option', {value, text})));
    const amount = h('select', {'aria-label': 'Kaç tane'}, 
      h('option', {value: 0, text: opened.mix ? `İlk ${MIX_LIMIT}` : 'Hepsi'}),
      ...COUNTS.filter((value) => !opened.mix || value < MIX_LIMIT)
        .map((value) => h('option', {value, text: `${channel ? 'En yeni' : 'İlk'} ${value}`})));
    const sizes = {};
    const buttons = OUTPUTS.map(([value, text]) => {
      sizes[value] = h('small');
      return h('button', {type: 'button', 'data-output': value}, h('span', {text}), sizes[value]);
    });
    const close = h('button', {class: 'close', type: 'button', 'aria-label': 'Kapat', text: '×'});
    const info = h('div', {class: 'info', role: 'status', 'aria-live': 'polite'});
    const sectionField = h('label', {}, 'Ne indirilsin?', section);
    sectionField.hidden = !channel;
    const amountField = h('label', {}, 'Kaç tane?', amount);
    const fill = h('div', {class: 'fill'});
    const left = h('span');
    const right = h('span');
    const toggle = h('button', {type: 'button'});
    const cancel = h('button', {type: 'button', text: 'İptal'});
    const progress = h('div', {class: 'progress'}, h('div', {class: 'track'}, fill), h('div', {class: 'numbers'}, left, right),
      h('div', {class: 'actions'}, toggle, cancel));
    progress.hidden = true;
    const node = h('div', {class: 'panel', role: 'dialog', 'aria-label': 'MultiTool'},
      h('div', {class: 'head'}, h('span', {text: channel ? 'Kanaldaki tüm videolar' : opened.mix ? 'Mix’teki tüm videolar' : 'Listedeki tüm videolar'}), close),
      info, sectionField, h('div', {class: 'row'}, h('label', {}, 'Video kalitesi', quality), amountField),
      h('div', {class: 'outputs'}, ...buttons), status, progress);
    layer.append(node);
    const mine = {node};
    panel = mine;
    let preview = null;
    let reading = 0;
    const tab = () => (channel ? section.value : 'all');
    const limit = () => (tab() === 'playlists' ? 0 : Number(amount.value) || 0);
    const say = (text, tone = '') => {
      status.textContent = text;
      status.className = `status ${tone}`.trim();
      schedule();
    };
    const lock = (busy) => buttons.forEach((button) => (button.disabled = busy));

    /* how many videos and gigabytes */
    function renderPreview(message = '') {
      info.className = preview || message ? 'info' : 'info loading';
      for (const small of Object.values(sizes)) small.textContent = '';
      if (message) {
        info.replaceChildren(message);
      } else if (!preview) {
        info.replaceChildren('Sayılıyor…');
      } else {
        const estimate = preview.estimate;
        const noun = preview.kind === 'playlists' ? 'oynatma listesi'
          : estimate?.shorts === preview.count ? 'Shorts' : 'video';
        info.replaceChildren(h('b', {text: `${preview.count.toLocaleString('tr-TR')} ${noun}`}));
        const size = estimate?.video[quality.value];
        const middle = size ? (size[0] + size[1]) / 2 : 0;
        const takes = preview.speed_bps > 0 ? Math.max(middle / preview.speed_bps, preview.pace_seconds || 0) : preview.pace_seconds || 0;
        const parts = [estimate && duration(estimate.seconds) && `${estimate.unknown ? '≈ ' : ''}${duration(estimate.seconds)} izleme`,
          preview.free_bytes && `diskte ${bytes(preview.free_bytes)} boş`,
          preview.have ? `${preview.have} tanesi zaten inmiş` : ''].filter(Boolean);
        info.append(parts.length ? ` · ${parts.join(' · ')}` : '');
        if (takes >= 60) {
          info.append(h('div', {}, `İnmesi ${preview.speed_bps > 0 ? '≈' : 'en az'} `, h('b', {text: duration(takes)}),
            middle > 0 && takes > 3600 ? ` · saatte ≈ ${bytes(middle / takes * 3600)}` : ''));
        }
        if (estimate) {
          sizes.video.textContent = range(size);
          sizes.audio.textContent = range(estimate.audio);
          sizes.transcript.textContent = range(estimate.transcript);
          if (preview.free_bytes && size[0] > preview.free_bytes) {
            info.append(h('div', {class: 'warn', text: 'Bu kalitede videolar diske sığmaz; kaliteyi düşür ya da sayıyı azalt.'}));
          } else if (preview.free_bytes && size[1] > preview.free_bytes) {
            info.append(h('div', {class: 'warn', text: 'Bu kalitede videolar diske sığmayabilir.'}));
          }
        }
      }
      schedule();
    }

    async function readPreview() {
      const turn = ++reading;
      preview = null;
      renderPreview();
      try {
        let job = await send({type: 'mt:list-preview', tab: tab(), limit: limit()});
        while (panel === mine && turn === reading && BUSY.has(job.status)) {
          await new Promise((resolve) => setTimeout(resolve, 700));
          if (panel === mine && turn === reading) job = await send({type: 'mt:list-status', id: job.id});
        }
        if (panel !== mine || turn !== reading) return;
        if (job.status === 'ready') preview = job;
        renderPreview(job.status === 'ready' ? '' : job.message || 'Liste okunamadı.');
      } catch (error) {
        if (panel === mine && turn === reading) renderPreview(error.message);
      }
    }

    /* progress of the list that was started here */
    mine.show = (job) => {
      const data = job.progress;
      progress.hidden = !data;
      lock(BUSY.has(job.status) && job.status !== 'confirm');
      if (data) {
        const active = data.counts.running + data.counts.waiting > 0;
        fill.style.width = `${Math.max(0, Math.min(100, data.percent))}%`;
        left.textContent = `${data.counts.completed}/${data.total - data.counts.cancelled} bitti${data.counts.failed ? ` · ${data.counts.failed} hata` : ''}`;
        right.textContent = [`%${Math.floor(data.percent)}`, data.downloaded_bytes ? bytes(data.downloaded_bytes) : '',
          data.speed_bps > 0 ? `${bytes(data.speed_bps)}/sn` : ''].filter(Boolean).join(' · ');
        toggle.textContent = active ? 'Duraklat' : 'Devam et';
        toggle.dataset.action = active ? 'pause' : 'resume';
        toggle.hidden = cancel.hidden = !active && !data.counts.paused;
      }
      if (data?.waiting_for === 'bot') {
        say('YouTube “bot değilim” doğrulaması istiyor; videolar sırada bekliyor, kendiliğinden yeniden denenecek.', 'error');
      } else if (BUSY.has(job.status)) {
        say([job.title, job.count ? `${job.count} ${tab() === 'playlists' ? 'liste' : 'video'}` : '', job.message].filter(Boolean).join(' · '));
      } else if (data?.status === 'completed') {
        say('Hepsi indi.', 'ok');
      } else {
        say(job.message, job.status === 'done' ? 'ok' : job.status === 'failed' ? 'error' : '');
      }
    };
    mine.lost = (error) => { lock(false); say(error.message, 'error'); };

    async function run(output) {
      lock(true);
      say('MultiTool’a gönderiliyor…');
      try {
        follow(await send({type: 'mt:list-start', tab: tab(), output, height: Number(quality.value) || 0, limit: limit()}), openedKey);
      } catch (error) {
        say(error.message, 'error');
        lock(false);
      }
    }

    async function groupAction(button, action) {
      const job = running?.job;
      if (!job) return;
      button.disabled = true;
      try {
        running.job = await send({type: 'mt:list-action', id: job.id, action});
        mine.show(running.job);
        renderPill();
      } catch (error) {
        say(error.message, 'error');
      } finally {
        button.disabled = false;
      }
    }

    for (const button of buttons) {
      button.addEventListener('click', (event) => event.isTrusted && run(button.dataset.output));
    }
    toggle.addEventListener('click', (event) => event.isTrusted && groupAction(toggle, toggle.dataset.action));
    let sure = false;
    cancel.addEventListener('click', (event) => {
      if (!event.isTrusted) return;
      if (!sure) {
        sure = true;
        cancel.textContent = 'Emin misin?';
        setTimeout(() => { sure = false; cancel.textContent = 'İptal'; }, 4000);
      } else {
        groupAction(cancel, 'cancel');
      }
    });
    close.addEventListener('click', closePanel);
    section.addEventListener('change', () => {
      amountField.hidden = tab() === 'playlists';
      readPreview();
    });
    amount.addEventListener('change', readPreview);
    quality.addEventListener('change', () => preview && renderPreview());
    amountField.hidden = tab() === 'playlists';
    send({type: 'mt:overlay-info'}).then((details) => {
      const height = String(details.defaults?.video_height || 0);
      if (QUALITIES.some(([value]) => String(value) === height)) quality.value = height;
      if (preview) renderPreview();
    }, () => {});
    readPreview();
    if (running?.key === openedKey && running.job) mine.show(running.job);
    schedule();
  }

  pill.addEventListener('click', (event) => {
    if (!event.isTrusted || justDragged) return;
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
