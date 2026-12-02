// IDM-style segmented progress bar. A full-width gradient with "remaining" covers on top
// keeps the colour continuous; thin dividers mark connection boundaries. DOM nodes are
// reused between updates (no flicker).

import { h } from '../dom.js';
import { progressPercent, segmentCovers } from '../logic/downloads.js';

export function createSegbar() {
  const layer = h('div', { class: 'segbar-layer' });
  const root = h('div', { class: 'segbar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100' }, layer);
  return { el: root, update: record => updateSegbar(root, layer, record) };
}

function sync(layer, className, count) {
  const nodes = [...layer.getElementsByClassName(className)];
  while (nodes.length < count) {
    const node = h('div', { class: className });
    layer.append(node);
    nodes.push(node);
  }
  for (let i = count; i < nodes.length; i += 1) nodes[i].remove();
  return nodes.slice(0, count);
}

function updateSegbar(root, layer, record) {
  const { covers, dividers, mode } = segmentCovers(record);
  root.dataset.mode = mode;
  root.dataset.status = record.status || '';
  const coverNodes = sync(layer, 'segbar-cover', covers.length);
  covers.forEach((cover, i) => {
    coverNodes[i].style.left = `${cover.left.toFixed(3)}%`;
    coverNodes[i].style.width = `${cover.width.toFixed(3)}%`;
  });
  const dividerNodes = sync(layer, 'segbar-divider', dividers.length);
  dividers.forEach((left, i) => { dividerNodes[i].style.left = `${left.toFixed(3)}%`; });
  const percent = progressPercent(record);
  if (percent === null) {
    root.removeAttribute('aria-valuenow');
    root.setAttribute('aria-valuetext', 'Boyut bilinmiyor');
  } else {
    root.setAttribute('aria-valuenow', String(Math.floor(percent)));
    root.removeAttribute('aria-valuetext');
  }
}
