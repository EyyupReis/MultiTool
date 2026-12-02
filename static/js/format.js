// Pure, DOM-free formatting helpers (tr-TR). Imported by the UI and by node tests.

const LOCALE = 'tr-TR';
const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];
const oneDecimal = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1, useGrouping: false });
const integer = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0, useGrouping: false });

function finite(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/** 1536 → "1,5 KB"; null → fallback. Binary (1024) units, like file managers. */
export function formatBytes(value, fallback = '—') {
  const number = finite(value);
  if (number === null) return fallback;
  const bytes = Math.max(0, number);
  const index = bytes < 1 ? 0 : Math.min(UNITS.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const scaled = bytes / 1024 ** index;
  const text = index === 0 ? integer.format(scaled) : oneDecimal.format(scaled);
  return `${text} ${UNITS[index]}`;
}

/** Bytes per second → "12,4 MB/sn". */
export function formatSpeed(bps, fallback = '—') {
  const number = finite(bps);
  if (number === null || number < 0) return fallback;
  return `${formatBytes(number)}/sn`;
}

/** Remaining seconds → "45 sn", "2 dk 5 sn", "1 sa 4 dk". */
export function formatEta(seconds, fallback = '—') {
  const number = finite(seconds);
  if (number === null || number < 0) return fallback;
  const total = Math.ceil(number);
  if (total === 0) return 'Bitiyor';
  if (total > 30 * 24 * 3600) return fallback;
  if (total < 60) return `${total} sn`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) {
    const rest = total % 60;
    return rest ? `${minutes} dk ${rest} sn` : `${minutes} dk`;
  }
  const hours = Math.floor(minutes / 60);
  if (hours < 48) {
    const rest = minutes % 60;
    return rest ? `${hours} sa ${rest} dk` : `${hours} sa`;
  }
  return `${Math.round(hours / 24)} gün`;
}

/** Media position → "02:05" or "1:02:05". */
export function formatClock(seconds) {
  const total = Math.max(0, Math.floor(finite(seconds) ?? 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Duration of a recording → "1 sa 2 dk", "12 dk", "45 sn". */
export function formatDuration(seconds) {
  const total = Math.round(finite(seconds) ?? 0);
  if (total <= 0) return '';
  if (total < 60) return `${total} sn`;
  const minutes = Math.round(total / 60);
  if (minutes < 60) return `${minutes} dk`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} sa ${m} dk` : `${h} sa`;
}

/** 37.46 → "%37,5" (Turkish puts the percent sign first). */
export function formatPercent(value, fallback = '—') {
  const number = finite(value);
  if (number === null) return fallback;
  const clamped = Math.min(100, Math.max(0, number));
  return `%${clamped >= 100 || clamped === 0 ? integer.format(clamped) : oneDecimal.format(clamped)}`;
}

/** ISO date → "25 Kas" (adds year when not the current year). */
export function formatDate(value, now = new Date()) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return '';
  const options = { day: 'numeric', month: 'short' };
  if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
  return date.toLocaleDateString(LOCALE, options);
}

/** ISO date → "25 Kas 14:05". */
export function formatDateTime(value, now = new Date()) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return '';
  const time = date.toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' });
  return `${formatDate(value, now)} ${time}`;
}

/** Integer count in tr-TR grouping → "1.234". */
export function formatCount(value) {
  return integer.format(finite(value) ?? 0);
}
