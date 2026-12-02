/*
 * Page link grabber (grabber.html?id=…): lists the links the service worker
 * collected from a tab, grouped by category, with search / extension /
 * "only this domain" filters, and adds the selection to MultiTool through
 * POST /api/downloads/bulk ("Hemen başlat" or "Kuyruğa ekle").
 */

import {createApi} from './api.js';
import {urlFilename} from './core.js';
import {bulkResultText, filterLinks, groupLinks, loadGrab, parseExtensions, submitLinks} from './grab.js';

const api = createApi({chrome});
const $ = (id) => document.getElementById(id);

const selected = new Set(); // URLs
const collapsed = new Set(); // category ids
let grab = null;
let visible = [];
let busy = false;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function chevron() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', 'M6 9l6 6 6-6');
  svg.append(path);
  return svg;
}

function displayName(link) {
  return link.download || urlFilename(link.url) || link.text || new URL(link.url).hostname;
}

function currentFilters() {
  return {
    extensions: parseExtensions($('extensions').value),
    search: $('search').value,
    sameDomain: $('same-domain').checked,
    pageUrl: grab?.pageUrl || '',
  };
}

function updateCounts() {
  const count = visible.filter((link) => selected.has(link.url)).length;
  $('selected').textContent = `${count} seçili`;
  $('start').disabled = busy || count === 0;
  $('queue').disabled = busy || count === 0;
  for (const section of document.querySelectorAll('.group')) {
    const urls = (section.dataset.urls || '').split('\n').filter(Boolean);
    const on = urls.filter((url) => selected.has(url)).length;
    const box = section.querySelector('.group-check');
    box.checked = on > 0 && on === urls.length;
    box.indeterminate = on > 0 && on < urls.length;
  }
}

function renderRow(link) {
  const row = element('li', 'row');
  const box = element('input', 'check');
  box.type = 'checkbox';
  box.checked = selected.has(link.url);
  box.setAttribute('aria-label', displayName(link));
  box.addEventListener('change', () => {
    if (box.checked) selected.add(link.url);
    else selected.delete(link.url);
    updateCounts();
  });
  const text = element('div', 'row-text');
  const name = element('span', 'row-name', displayName(link));
  const url = element('span', 'row-url', link.text && link.text !== name.textContent ? `${link.text} · ${link.url}` : link.url);
  name.title = link.url;
  url.title = link.url;
  text.append(name, url);
  const badge = element('span', 'badge', link.extension || link.tag || '—');
  row.append(box, text, badge);
  row.addEventListener('click', (event) => {
    if (event.target === box) return;
    box.checked = !box.checked;
    box.dispatchEvent(new Event('change'));
  });
  return row;
}

function render() {
  if (!grab) return;
  visible = filterLinks(grab.links, currentFilters());
  const groups = groupLinks(visible);
  const container = $('groups');
  const fragment = document.createDocumentFragment();
  for (const group of groups) {
    const section = element('section', `group${collapsed.has(group.id) ? ' collapsed' : ''}`);
    section.dataset.urls = group.links.map((link) => link.url).join('\n');
    const head = element('div', 'group-head');
    const all = element('input', 'check group-check');
    all.type = 'checkbox';
    all.setAttribute('aria-label', `${group.label}: tümünü seç`);
    all.addEventListener('change', () => {
      for (const link of group.links) {
        if (all.checked) selected.add(link.url);
        else selected.delete(link.url);
      }
      for (const box of section.querySelectorAll('.row .check')) box.checked = all.checked;
      updateCounts();
    });
    const title = element('h2', '', group.label);
    const count = element('span', 'count', String(group.links.length));
    const toggle = element('button', 'collapse');
    toggle.type = 'button';
    toggle.setAttribute('aria-label', `${group.label} grubunu daralt/genişlet`);
    toggle.append(chevron());
    toggle.addEventListener('click', () => {
      section.classList.toggle('collapsed');
      if (section.classList.contains('collapsed')) collapsed.add(group.id);
      else collapsed.delete(group.id);
    });
    head.append(all, title, count, toggle);
    const rows = element('ul', 'rows');
    rows.append(...group.links.map(renderRow));
    section.append(head, rows);
    fragment.append(section);
  }
  container.replaceChildren(fragment);
  $('empty').hidden = groups.length > 0;
  $('total').textContent =
    visible.length === grab.links.length ? `${grab.links.length} bağlantı` : `${visible.length} / ${grab.links.length} bağlantı`;
  updateCounts();
}

let renderTimer = 0;
function scheduleRender() {
  clearTimeout(renderTimer);
  renderTimer = setTimeout(render, 120);
}

function setResult(text, tone = '') {
  const result = $('result');
  result.className = `result${tone ? ` ${tone}` : ''}`;
  result.textContent = text;
  result.title = text;
}

async function submit(start) {
  const links = visible.filter((link) => selected.has(link.url));
  if (!links.length || busy) return;
  busy = true;
  updateCounts();
  setResult(`${links.length} bağlantı MultiTool'a gönderiliyor…`);
  try {
    const outcome = await submitLinks({chrome, api, links, start, userAgent: navigator.userAgent});
    setResult(bulkResultText(outcome, start), 'ok');
    for (const link of links) selected.delete(link.url);
    render();
  } catch (failure) {
    setResult(failure?.message || 'MultiTool isteği tamamlayamadı.', 'error');
  } finally {
    busy = false;
    updateCounts();
  }
}

$('search').addEventListener('input', scheduleRender);
$('extensions').addEventListener('input', scheduleRender);
$('same-domain').addEventListener('change', render);
$('select-all').addEventListener('click', () => {
  for (const link of visible) selected.add(link.url);
  render();
});
$('select-none').addEventListener('click', () => {
  for (const link of visible) selected.delete(link.url);
  render();
});
$('start').addEventListener('click', () => submit(true));
$('queue').addEventListener('click', () => submit(false));

async function init() {
  const id = new URLSearchParams(location.search).get('id');
  grab = await loadGrab(chrome, id);
  if (!grab) {
    $('page').textContent = 'Bağlantı listesi bulunamadı. Sayfada sağ tıklayıp yeniden deneyin.';
    $('empty').hidden = false;
    updateCounts();
    return;
  }
  $('page').textContent = grab.title ? `${grab.title} — ${grab.pageUrl}` : grab.pageUrl;
  $('page').title = grab.pageUrl;
  if (grab.title) document.title = `${grab.title} · Bağlantılar`;
  // Files are pre-selected; plain page links ("Diğer") are not.
  for (const link of grab.links) if (link.category !== 'other') selected.add(link.url);
  render();
  $('search').focus();
}

void init();
