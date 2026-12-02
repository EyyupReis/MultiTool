// Pure scheduler helpers: settings.scheduler normalisation, summaries, next-run and
// countdown texts. Day 0 = Monday (contract §5). No DOM access.

export const DAYS = [
  { id: 0, label: 'Pzt', name: 'Pazartesi' },
  { id: 1, label: 'Sal', name: 'Salı' },
  { id: 2, label: 'Çar', name: 'Çarşamba' },
  { id: 3, label: 'Per', name: 'Perşembe' },
  { id: 4, label: 'Cum', name: 'Cuma' },
  { id: 5, label: 'Cmt', name: 'Cumartesi' },
  { id: 6, label: 'Paz', name: 'Pazar' },
];

export const AFTER_DONE = [
  { id: 'none', label: 'Hiçbir şey' },
  { id: 'notify', label: 'Bildirim göster' },
  { id: 'sleep', label: 'Uyku moduna geç' },
  { id: 'shutdown', label: 'Bilgisayarı kapat' },
];
const AFTER_DONE_IDS = new Set(AFTER_DONE.map(option => option.id));

export const DEFAULT_SCHEDULER = Object.freeze({
  enabled: false, start_time: '', stop_time: '', days: [0, 1, 2, 3, 4, 5, 6], after_done: 'none',
});

export function isValidTime(value) {
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(String(value || ''));
}

/** Clean form values into the exact `settings.scheduler` payload. */
export function normalizeScheduler(values = {}) {
  const days = [...new Set((Array.isArray(values.days) ? values.days : [])
    .map(Number).filter(day => Number.isInteger(day) && day >= 0 && day <= 6))].sort((a, b) => a - b);
  return {
    enabled: Boolean(values.enabled),
    start_time: isValidTime(values.start_time) ? values.start_time : '',
    stop_time: isValidTime(values.stop_time) ? values.stop_time : '',
    days,
    after_done: AFTER_DONE_IDS.has(values.after_done) ? values.after_done : 'none',
  };
}

/** Problem with a normalised scheduler ('' when it can be saved). */
export function schedulerError(scheduler) {
  if (!scheduler.enabled) return '';
  if (!scheduler.start_time) return 'Başlama saatini gir (SS:DD).';
  if (!scheduler.days.length) return 'En az bir gün seç.';
  if (scheduler.stop_time && scheduler.stop_time === scheduler.start_time) return 'Durdurma saati başlama saatinden farklı olmalı.';
  return '';
}

/** [0..6] → "Her gün"; [0..4] → "Hafta içi"; [5,6] → "Hafta sonu"; else "Pzt, Çar, Cum". */
export function daysSummary(days) {
  const list = [...new Set(days || [])].sort((a, b) => a - b);
  if (list.length === 7) return 'Her gün';
  if (list.length === 0) return 'Gün seçilmedi';
  if (list.join() === '0,1,2,3,4') return 'Hafta içi';
  if (list.join() === '5,6') return 'Hafta sonu';
  return list.map(day => DAYS[day]?.label).filter(Boolean).join(', ');
}

/** One-line card summary: "Kapalı" or "Her gün 02:00–08:00". */
export function schedulerSummary(scheduler) {
  const value = normalizeScheduler(scheduler || {});
  if (!value.enabled || !value.start_time) return 'Kapalı';
  const window = value.stop_time ? `${value.start_time}–${value.stop_time}` : `${value.start_time}’de başlar`;
  return `${daysSummary(value.days)} ${window}`;
}

export function afterDoneLabel(id) {
  return AFTER_DONE.find(option => option.id === id)?.label || AFTER_DONE[0].label;
}

const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();

/** ISO time → "Bugün 02:00", "Yarın 02:00", "Cuma 02:00" (within a week) or "28 Kas 02:00". */
export function nextRunText(value, now = new Date()) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const time = `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  if (sameDay(date, now)) return `Bugün ${time}`;
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  if (sameDay(date, tomorrow)) return `Yarın ${time}`;
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = (date - startOfToday) / 86400000;
  if (days > 0 && days < 7) return `${DAYS[(date.getDay() + 6) % 7].name} ${time}`;
  const day = date.toLocaleDateString('tr-TR', { day: 'numeric', month: 'short' });
  return `${day} ${time}`;
}

/** Whole seconds until an ISO deadline (never negative). */
export function secondsLeft(deadline, now = Date.now()) {
  const at = new Date(deadline).getTime();
  if (Number.isNaN(at)) return 0;
  return Math.max(0, Math.ceil((at - now) / 1000));
}

/** Banner text for a pending power action. */
export function pendingActionText(action, seconds) {
  const left = Math.max(0, Math.round(Number(seconds) || 0));
  if (action === 'sleep') return `Bilgisayar ${left} sn içinde uyku moduna geçecek`;
  return `Bilgisayar ${left} sn içinde kapatılacak`;
}

/** Whether the after-done choice needs the "power action" warning. */
export const isPowerAction = id => id === 'sleep' || id === 'shutdown';
