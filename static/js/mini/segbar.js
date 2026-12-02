// IDM-style segmented bar for the mini window. Every connection's byte range is its own
// cell; the filled part of each cell carries a slice of one continuous brand gradient
// (background sized to the whole bar), live connections get a moving sheen + bright edge.
// Nodes are reused between polls so CSS width transitions stay smooth.

import { barModel, overallPercent } from './logic.js';

export function createSegbar(root, layer) {
  function sync(count) {
    while (layer.children.length < count) {
      const seg = document.createElement('div');
      seg.className = 'seg';
      const fill = document.createElement('div');
      fill.className = 'seg-fill';
      seg.append(fill);
      layer.append(seg);
    }
    while (layer.children.length > count) layer.lastElementChild.remove();
    return [...layer.children];
  }

  function update(record) {
    const { mode, parts } = barModel(record);
    root.dataset.mode = mode;
    root.dataset.status = record?.status || '';
    const width = root.clientWidth || 1;
    const nodes = sync(parts.length);
    parts.forEach((part, i) => {
      const seg = nodes[i];
      const fill = seg.firstElementChild;
      seg.dataset.state = part.state;
      seg.style.left = `${part.left.toFixed(4)}%`;
      seg.style.width = `${part.width.toFixed(4)}%`;
      fill.style.width = `${(part.done * 100).toFixed(3)}%`;
      fill.style.backgroundSize = `${width}px 100%`;
      fill.style.backgroundPosition = `${(-(part.left / 100) * width).toFixed(2)}px 0`;
    });
    const percent = overallPercent(record);
    if (percent === null) {
      root.removeAttribute('aria-valuenow');
      root.setAttribute('aria-valuetext', 'Boyut bilinmiyor');
    } else {
      root.setAttribute('aria-valuenow', String(Math.floor(percent)));
      root.removeAttribute('aria-valuetext');
    }
  }

  return { update };
}
