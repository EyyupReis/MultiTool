// Zamanlayıcı dialog: settings.scheduler (enable, start/stop time, days, after-done action).
// Saves through PUT /api/settings {scheduler: {...}} and shows next_start/next_stop.

import { byId, h, setHidden, setText } from '../dom.js';
import {
  AFTER_DONE, DAYS, isPowerAction, nextRunText, normalizeScheduler, schedulerError,
} from '../logic/scheduler.js';
import { refreshScheduler, sched } from '../scheduler.js';
import { flushSettings, state, updateSettings } from '../state.js';
import { closeOnBackdrop } from './dialogs.js';
import { toast } from './toast.js';

const el = id => byId(id);
let wired = false;
let days = new Set();

function wire() {
  wired = true;
  const dialog = el('sched-dialog');
  closeOnBackdrop(dialog);
  el('sched-close').addEventListener('click', () => dialog.close());
  el('sched-cancel').addEventListener('click', () => dialog.close());
  el('sched-after').replaceChildren(...AFTER_DONE.map(option => h('option', { value: option.id, text: option.label })));
  el('sched-days').replaceChildren(...DAYS.map(day => h('button', {
    type: 'button', class: 'day-chip', dataset: { day: String(day.id) }, 'aria-pressed': 'false', title: day.name, 'aria-label': day.name,
  }, day.label)));
  el('sched-days').addEventListener('click', event => {
    const chip = event.target.closest('[data-day]');
    if (!chip || chip.disabled) return;
    const day = Number(chip.dataset.day);
    if (days.has(day)) days.delete(day);
    else days.add(day);
    renderDays();
  });
  for (const preset of dialog.querySelectorAll('[data-days]')) {
    preset.addEventListener('click', () => {
      days = new Set(preset.dataset.days.split(',').map(Number));
      renderDays();
    });
  }
  el('sched-enabled').addEventListener('change', renderEnabled);
  el('sched-after').addEventListener('change', renderWarning);
  for (const id of ['sched-start', 'sched-stop']) el(id).addEventListener('input', () => setHidden(el('sched-error'), true));
  el('sched-form').addEventListener('submit', event => {
    event.preventDefault();
    save();
  });
}

function renderDays() {
  for (const chip of el('sched-days').children) chip.setAttribute('aria-pressed', String(days.has(Number(chip.dataset.day))));
  setHidden(el('sched-error'), true);
}

function renderEnabled() {
  const enabled = el('sched-enabled').checked;
  el('sched-body').classList.toggle('is-off', !enabled);
  for (const node of el('sched-body').querySelectorAll('input, button')) node.disabled = !enabled;
  setHidden(el('sched-error'), true);
}

function renderWarning() {
  setHidden(el('sched-warning'), !isPowerAction(el('sched-after').value));
}

function renderNext(status) {
  const saved = normalizeScheduler(state.settings.scheduler || {});
  const start = nextRunText(status?.next_start);
  const stop = nextRunText(status?.next_stop);
  const parts = [];
  if (start) parts.push(`Sonraki başlama: ${start}`);
  if (stop) parts.push(`durdurma: ${stop}`);
  setText(el('sched-next-text'), parts.join(' · '));
  setHidden(el('sched-next'), !saved.enabled || !parts.length);
}

function values() {
  return normalizeScheduler({
    enabled: el('sched-enabled').checked,
    start_time: el('sched-start').value,
    stop_time: el('sched-stop').value,
    days: [...days],
    after_done: el('sched-after').value,
  });
}

async function save() {
  const scheduler = values();
  const problem = schedulerError(scheduler);
  if (problem) {
    setText(el('sched-error'), problem);
    setHidden(el('sched-error'), false);
    return;
  }
  el('sched-save').disabled = true;
  try {
    updateSettings({ scheduler });
    const saved = await flushSettings();
    if (!saved) return;   // the settings queue already reported the error
    el('sched-dialog').close();
    toast(scheduler.enabled ? 'Zamanlayıcı kaydedildi.' : 'Zamanlayıcı ayarları kaydedildi.', { type: 'success' });
    refreshScheduler();
  } finally {
    el('sched-save').disabled = false;
  }
}

export function openSchedulerDialog() {
  if (!wired) wire();
  const current = normalizeScheduler(state.settings.scheduler || {});
  el('sched-enabled').checked = current.enabled;
  el('sched-start').value = current.start_time;
  el('sched-stop').value = current.stop_time;
  days = new Set(current.days.length ? current.days : [0, 1, 2, 3, 4, 5, 6]);
  el('sched-after').value = current.after_done;
  renderDays();
  renderEnabled();
  renderWarning();
  renderNext(sched.status);
  setHidden(el('sched-error'), true);
  const dialog = el('sched-dialog');
  if (!dialog.open) dialog.showModal();
  el('sched-enabled').focus();
  refreshScheduler().then(status => { if (dialog.open) renderNext(status); });
}
