// Pure helpers of the list (playlist / channel) progress: texts and sizes. No DOM.

import { formatBytes, formatDuration, formatEta, formatPercent, formatSpeed } from '../format.js';

/** "≈ 1,2 – 3,4 GB" (or one number when both ends look the same); '' for nothing. */
export function sizeRange(range) {
  const [low, high] = (range || []).map(Number);
  if (!(high > 0)) return '';
  const a = formatBytes(low);
  const b = formatBytes(high);
  if (a === b) return `≈ ${b}`;
  const [valueA, unitA] = a.split(' ');
  const unitB = b.split(' ')[1];
  return unitA === unitB ? `≈ ${valueA} – ${b}` : `≈ ${a} – ${b}`;
}

/**
 * Size of the chosen entries from the server's rate table (POST /api/media/list → rates).
 * Returns {low, high, seconds, unknown}; sizes are 0 when nothing is chosen.
 */
export function estimateSize(entries, selected, rates, { video, audio, transcript, height = 0 }) {
  const result = { low: 0, high: 0, seconds: 0, unknown: 0 };
  if (!rates?.video) return result;
  const chosen = entries.filter(entry => selected.has(entry.url));
  const average = list => {
    const known = list.filter(entry => Number(entry.duration) > 0);
    return known.length ? known.reduce((sum, entry) => sum + Number(entry.duration), 0) / known.length : 0;
  };
  const meanShort = average(chosen.filter(entry => entry.short)) || rates.short_seconds;
  const meanLong = average(chosen.filter(entry => !entry.short)) || rates.unknown_seconds;
  const pick = limit => {
    const heights = Object.keys(rates.video).map(Number).filter(Boolean).sort((a, b) => b - a);
    return rates.video[String(heights.find(value => value <= limit) ?? heights.at(-1))];
  };
  for (const entry of chosen) {
    const known = Number(entry.duration) > 0;
    const seconds = known ? Number(entry.duration) : entry.short ? meanShort : meanLong;
    if (!known) result.unknown += 1;
    result.seconds += seconds;
    const rate = entry.short ? pick(Math.min(height || 1080, 1080)) : height ? pick(height) : rates.video['0'];
    if (video) { result.low += seconds * rate[0] / 8; result.high += seconds * rate[1] / 8; }
    if (audio) { result.low += seconds * rates.audio[0] / 8; result.high += seconds * rates.audio[1] / 8; }
    if (transcript) { result.low += rates.transcript_bytes / 3; result.high += rates.transcript_bytes; }
  }
  return result;
}

/** 5400 → "1 sa 30 dk"; below a minute ''. */
export function hours(seconds) {
  const minutes = Math.round((Number(seconds) || 0) / 60);
  if (minutes < 1) return '';
  if (minutes < 60) return `${minutes} dk`;
  const rest = minutes % 60;
  return `${Math.floor(minutes / 60)} sa${rest ? ` ${rest} dk` : ''}`;
}

/** Seconds a download of low–high bytes takes: the line or YouTube's pace, whichever is slower. */
export function takesSeconds(size, speed, paceSeconds) {
  const line = speed > 0 ? (size.low + size.high) / 2 / speed : 0;
  return Math.max(line, Number(paceSeconds) || 0);
}

/** Count, size, time and data per hour of a list job ("confirm" state) for the chosen options. */
export function forecast(job, { output = 'video', height = 0, limit = 0 }) {
  const count = limit > 0 ? Math.min(limit, job.count) : job.count;
  const part = job.count > 0 ? count / job.count : 0;
  const estimate = job.estimate;
  let range = [0, 0];
  if (estimate) {
    if (output === 'video') {
      const known = Object.keys(estimate.video).map(Number).filter(Boolean).sort((a, b) => b - a);
      range = estimate.video[String(height ? known.find(value => value <= height) ?? known.at(-1) : 0)];
    } else range = estimate[output];
  }
  const size = { low: range[0] * part, high: range[1] * part };
  const takes = takesSeconds(size, job.speed_bps, (job.pace_seconds || 0) * part);
  return { count, ...size, seconds: estimate ? estimate.seconds * part : 0, takes: takes >= 60 ? takes : 0,
    measured: job.speed_bps > 0, perHour: takes > 3600 ? (size.low + size.high) / 2 / takes * 3600 : 0 };
}

/** "Yaklaşık boyut ≈ 1 – 2 GB · 12 sa · diskte 120 GB boş" */
export function sizeSummary(size, freeBytes, takes = 0) {
  const range = sizeRange([size.low, size.high]);
  if (!range) return '';
  const parts = [`Toplam boyut ${range}`];
  if (size.seconds > 0) parts.push(formatDuration(size.seconds));
  if (hours(takes)) parts.push(`inmesi ≈ ${hours(takes)}`);
  if (freeBytes > 0) parts.push(`diskte ${formatBytes(freeBytes)} boş`);
  return parts.join(' · ');
}

/** 'full' = surely too big, 'tight' = may not fit, '' = fine / unknown. */
export function diskState(size, freeBytes) {
  if (!(freeBytes > 0)) return '';
  if (size.low > freeBytes) return 'full';
  return size.high > freeBytes ? 'tight' : '';
}

const NOUNS = { video: 'video', audio: 'ses', transcript: 'transkript' };

export function groupTitle(group) {
  return group?.title || 'Liste';
}

/** "12 / 412 video bitti" */
export function groupCount(group) {
  const counts = group?.counts || {};
  const wanted = (group?.total || 0) - (counts.cancelled || 0);
  return `${counts.completed || 0} / ${wanted} ${NOUNS[group?.kind] || 'video'} bitti`;
}

export function groupBytes(group) {
  if (!group) return '';
  const done = formatBytes(group.downloaded_bytes || 0);
  if (!group.total_bytes) return done;
  return `${done} / ${group.estimated ? '≈ ' : ''}${formatBytes(group.total_bytes)}`;
}

export function groupEta(group) {
  if (!group || group.status !== 'active' || group.waiting_for || !(group.eta_seconds > 0)) return '';
  const text = formatEta(group.eta_seconds, '');
  return text ? `${group.estimated ? '≈ ' : ''}${text} kaldı` : '';
}

export function groupChips(group) {
  const counts = group?.counts || {};
  return [
    ['running', 'iniyor', 'accent'], ['waiting', 'sırada', 'muted'], ['paused', 'duraklatıldı', 'warning'],
    ['completed', 'bitti', 'success'], ['failed', 'hata', 'danger'], ['cancelled', 'iptal', 'muted'],
  ].filter(([key]) => counts[key] > 0).map(([key, text, tone]) => ({ key, text: `${counts[key]} ${text}`, tone }));
}

const STATUS = { active: ['İndiriliyor', 'accent'], paused: ['Duraklatıldı', 'warning'], failed: ['Hata var', 'danger'],
  completed: ['Bitti', 'success'], cancelled: ['İptal edildi', 'muted'] };

export function groupStatus(group) {
  if (group?.waiting_for === 'bot') return { text: 'YouTube bekleniyor', tone: 'warning' };
  const [text, tone] = STATUS[group?.status] || ['—', 'muted'];
  return { text, tone };
}

/** Text of the "not a bot" note; '' when YouTube answers normally. */
export function botText(wait) {
  const seconds = Math.max(0, Math.round(Number(wait) || 0));
  const when = seconds > 0 ? `${formatEta(seconds, 'birazdan')} sonra kendiliğinden yeniden denenecek` : 'şimdi bir video deneniyor';
  return `YouTube bu bağlantıdan “bot değilim” doğrulaması istiyor; ${when}. Hiçbir video kaybolmaz, sırada bekler.`;
}

/** Window title: "%42 · 12/412 · Kanal" */
export function groupWindowTitle(group) {
  const counts = group?.counts || {};
  return `${formatPercent(group?.percent || 0)} · ${counts.completed || 0}/${group?.total || 0} · ${groupTitle(group)}`;
}

export function currentLine(item) {
  const total = Number(item.total_bytes) || 0;
  const done = Number(item.downloaded_bytes) || 0;
  if (item.status === 'merging') return 'Birleştiriliyor…';
  if (!total) return item.status === 'probing' ? 'İnceleniyor…' : item.message || 'Hazırlanıyor…';
  const speed = item.speed_bps > 0 ? ` · ${formatSpeed(item.speed_bps)}` : '';
  return `${formatPercent(Math.min(100, done * 100 / total))} · ${formatBytes(total)}${speed}`;
}
