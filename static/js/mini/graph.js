// Live speed sparkline (last 60 s) on a HiDPI-aware canvas. The window keeps its own
// samples (one per poll); geometry comes from the pure sparkline() helper.

import { formatSpeed } from '../format.js';
import { GRAPH_WINDOW_MS, pushSample, sparkline } from './logic.js';

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

export function createSpeedGraph(canvas, labels) {
  let samples = [];
  let frame = 0;

  function add(value, t = Date.now()) {
    samples = pushSample(samples, t, value, GRAPH_WINDOW_MS);
    schedule();
  }

  function reset() {
    samples = [];
    schedule();
  }

  function schedule() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      draw();
    });
  }

  function draw() {
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(1, Math.round(rect.width));
    const height = Math.max(1, Math.round(rect.height));
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    // Faint horizontal guides at 50% / 100% of the axis ceiling.
    ctx.strokeStyle = cssVar('--border', '#2a2f3a');
    ctx.lineWidth = 1;
    ctx.setLineDash([2, 4]);
    for (const f of [0.5]) {
      const y = Math.round(4 + (height - 5) * (1 - f)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }
    ctx.setLineDash([]);

    const geo = sparkline(samples, { now: Date.now(), width, height, padTop: 6, padBottom: 1 });
    labels.current.textContent = samples.length ? formatSpeed(geo.current) : '—';
    labels.peak.textContent = samples.length ? formatSpeed(geo.peak) : '—';
    labels.max.textContent = geo.peak > 0 ? formatSpeed(geo.max) : '';
    labels.empty.hidden = samples.length > 1;
    if (geo.points.length < 2) return;

    const a = '#6d5dfc';
    const b = '#22d3ee';
    const line = ctx.createLinearGradient(0, 0, width, 0);
    line.addColorStop(0, a);
    line.addColorStop(1, b);
    const area = ctx.createLinearGradient(0, 0, 0, height);
    area.addColorStop(0, 'rgba(109, 93, 252, 0.38)');
    area.addColorStop(1, 'rgba(34, 211, 238, 0.02)');

    const path = new Path2D();
    geo.points.forEach(([x, y], i) => (i ? path.lineTo(x, y) : path.moveTo(x, y)));

    const fill = new Path2D(path);
    const last = geo.points[geo.points.length - 1];
    fill.lineTo(last[0], geo.baseline);
    fill.lineTo(geo.points[0][0], geo.baseline);
    fill.closePath();
    ctx.fillStyle = area;
    ctx.fill(fill);

    ctx.strokeStyle = line;
    ctx.lineWidth = 1.75;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.stroke(path);

    // Current-value dot.
    ctx.fillStyle = b;
    ctx.beginPath();
    ctx.arc(Math.min(last[0], width - 3), last[1], 2.75, 0, Math.PI * 2);
    ctx.fill();
  }

  window.addEventListener('resize', schedule);
  window.addEventListener('mini-theme', schedule);
  return { add, reset, draw: schedule };
}
