// Pure helpers for the one-click browser-extension setup: Turkish suffixes for browser names,
// status → label mapping, button text, restart prompt, poll verdicts and manual-install steps.
// No DOM, no fetch — covered by tests/test_ui_transfer.cjs.

export const BANNER_DISMISS_KEY = 'multitool-ext-banner-dismissed';
export const POLL_INTERVAL_MS = 2000;
export const POLL_MAX_ATTEMPTS = 15; // ~30 s
/** A browser that reports `loaded: null` cannot be inspected; stop waiting once it has been running this long. */
export const NULL_SETTLE_ATTEMPTS = 3;

const VOWELS = 'aeıioöuü';
const BACK = 'aıou';
const VOICELESS = 'fstkçşhp';
// Pronunciation of the last word (written Turkish rules fail on silent endings: "Brave", "Chrome").
const PHONETIC = {
  brave: { vowel: 'e', end: 'v' },
  chrome: { vowel: 'o', end: 'm' },
  chromium: { vowel: 'u', end: 'm' },
  edge: { vowel: 'e', end: 'c' },
  origin: { vowel: 'i', end: 'n' },
  vivaldi: { vowel: 'i', end: 'i' },
  opera: { vowel: 'a', end: 'a' },
};

function sound(name) {
  const word = String(name || '').trim().split(/\s+/).pop().toLocaleLowerCase('tr-TR');
  if (PHONETIC[word]) return PHONETIC[word];
  const letters = [...word].filter(ch => /\p{L}/u.test(ch));
  const vowel = [...letters].reverse().find(ch => VOWELS.includes(ch)) || 'e';
  return { vowel, end: letters.at(-1) || 'e' };
}

/**
 * Turkish case suffix after an apostrophe: dat "Brave'e", gen "Chrome'un", acc "Edge'i",
 * loc "Brave'de" / "Chrome'da". Unknown cases return the bare name.
 */
export function withSuffix(name, kind) {
  const base = String(name || '').trim();
  if (!base) return '';
  const { vowel, end } = sound(base);
  const back = BACK.includes(vowel);
  const endsVowel = VOWELS.includes(end);
  const narrow = { a: 'ı', ı: 'ı', o: 'u', u: 'u', e: 'i', i: 'i', ö: 'ü', ü: 'ü' }[vowel] || 'i';
  const wide = back ? 'a' : 'e';
  const suffix = {
    dat: (endsVowel ? 'y' : '') + wide,
    gen: (endsVowel ? 'n' : '') + narrow + 'n',
    acc: (endsVowel ? 'y' : '') + narrow,
    loc: (VOICELESS.includes(end) ? 't' : 'd') + wide,
  }[kind];
  return suffix ? `${base}'${suffix}` : base;
}

/** "Brave", "Brave ve Chrome", "Brave, Edge ve Chrome" */
export function joinNames(names) {
  const list = (names || []).filter(Boolean);
  if (list.length <= 1) return list[0] || '';
  return `${list.slice(0, -1).join(', ')} ve ${list.at(-1)}`;
}

const list = value => (Array.isArray(value) ? value : []);

export function installedBrowsers(status) {
  return list(status?.browsers).filter(b => b && b.installed);
}

export function browserName(status, id) {
  const found = list(status?.browsers).find(b => b?.id === id);
  return found?.name || String(id || '');
}

/**
 * Status line for one browser row.
 * `restarted` = MultiTool restarted this browser in this session (so `loaded: null` most likely means "active").
 */
export function browserState(browser, { restarted = false } = {}) {
  if (!browser || !browser.installed) return { key: 'absent', tone: 'muted', label: 'Bu bilgisayarda bulunamadı' };
  if (browser.loaded === true) return { key: 'loaded', tone: 'success', label: 'Uzantı yüklü ✓' };
  if (browser.autoload_configured) {
    if (restarted && browser.loaded === null && browser.running) {
      return { key: 'restarted', tone: 'success', label: 'Otomatik yükleme ayarlı · yeniden başlatıldı ✓' };
    }
    if (browser.running) {
      return { key: 'restart', tone: 'warning', label: 'Otomatik yükleme ayarlı · tarayıcı yeniden başlatılınca etkinleşir' };
    }
    return { key: 'configured', tone: 'accent', label: 'Otomatik yükleme ayarlı · tarayıcı açılınca etkinleşir' };
  }
  return { key: 'missing', tone: 'muted', label: 'Uzantı kurulu değil' };
}

export function allLoaded(status) {
  const browsers = installedBrowsers(status);
  return browsers.length > 0 && browsers.every(b => b.loaded === true);
}

/** Primary button text: named for a single detected browser, generic otherwise. */
export function installLabel(status) {
  const browsers = installedBrowsers(status);
  if (browsers.length === 1) return `Uzantıyı ${withSuffix(browsers[0].name, 'dat')} ekle`;
  return 'Uzantıyı tarayıcıya ekle';
}

/** Short subject for messages: "Brave Origin" for one browser, "Tarayıcı" otherwise. */
export function subjectName(status) {
  const browsers = installedBrowsers(status);
  return browsers.length === 1 ? browsers[0].name : '';
}

/** First-run banner: a browser is present, nothing loaded yet, and auto-load is not set up. */
export function shouldNudge(status, dismissed = false) {
  if (dismissed || !status) return false;
  const browsers = installedBrowsers(status);
  if (!browsers.length || browsers.some(b => b.loaded === true)) return false;
  return browsers.some(b => b.loaded !== true && !b.autoload_configured);
}

/** confirmDialog options for the "restart now?" question. */
export function restartPrompt(names) {
  const subject = joinNames(names);
  const who = subject ? withSuffix(subject, 'gen') : 'Tarayıcının';
  return {
    title: 'Yeniden başlatma gerekiyor',
    message: `${who} yeniden başlatılması gerekiyor. Açık sekmelerin geri yüklenir. Şimdi yeniden başlatılsın mı?`,
    confirmLabel: 'Yeniden başlat',
    cancelLabel: 'Sonra',
  };
}

/**
 * Decide after each status poll following a restart.
 * → 'loaded' (all targets report loaded), 'restarted' (running again but not inspectable, or timed out
 *   without a negative answer), 'failed' (timed out and a target reports loaded: false), or 'wait'.
 */
export function pollVerdict(status, ids, attempt, maxAttempts = POLL_MAX_ATTEMPTS) {
  const wanted = new Set(list(ids));
  const targets = installedBrowsers(status).filter(b => !wanted.size || wanted.has(b.id));
  if (targets.length && targets.every(b => b.loaded === true)) return 'loaded';
  if (attempt < maxAttempts) {
    const settled = targets.length && targets.every(b => b.loaded === true || (b.loaded === null && b.running));
    return settled && attempt >= NULL_SETTLE_ATTEMPTS ? 'restarted' : 'wait';
  }
  return targets.some(b => b.loaded === false) ? 'failed' : 'restarted';
}

const SCHEMES = { edge: 'edge://extensions', chrome: 'chrome://extensions', chromium: 'chrome://extensions' };
export function extensionsUrl(browserId) {
  const id = String(browserId || '');
  if (SCHEMES[id]) return SCHEMES[id];
  return id.startsWith('brave') || !id ? 'brave://extensions' : 'chrome://extensions';
}

/**
 * Manual "Load unpacked" steps. Uses the server's `manual_steps` when present, otherwise
 * Turkish defaults for the given browser ({id, name}) and folder.
 */
export function manualSteps(serverSteps, folder, browser) {
  const given = list(serverSteps).map(s => (typeof s === 'string' ? s.trim() : '')).filter(Boolean);
  if (given.length) return given;
  const name = browser?.name || 'Brave';
  const path = folder || 'browser-extension klasörünün yolu';
  return [
    `${withSuffix(name, 'loc')} adres çubuğuna ${extensionsUrl(browser?.id)} yaz ve Enter’a bas.`,
    'Sağ üstte “Geliştirici modu”nu aç.',
    '“Paketlenmemiş öğe yükle” düğmesine bas.',
    `Açılan pencerede Ctrl+L’ye bas, şu yolu yapıştır ve “Seç”e bas: ${path}`,
  ];
}

/**
 * Split a step into plain and code parts so paths, URLs and shortcuts render as <code>/<kbd>.
 * → [{text, kind: 'text'|'code'|'kbd'}]
 */
export function splitStep(text, folder) {
  const source = String(text || '');
  const escape = value => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const patterns = ['[a-z]+://extensions\\S*?(?=[\\s,.;:]*(?:\\s|$))', 'Ctrl\\+[A-Z]'];
  if (folder) patterns.unshift(escape(folder));
  const re = new RegExp(`(${patterns.join('|')})`, 'g');
  const parts = [];
  let last = 0;
  for (const match of source.matchAll(re)) {
    if (match.index > last) parts.push({ text: source.slice(last, match.index), kind: 'text' });
    parts.push({ text: match[0], kind: /^Ctrl\+/.test(match[0]) ? 'kbd' : 'code' });
    last = match.index + match[0].length;
  }
  if (last < source.length) parts.push({ text: source.slice(last), kind: 'text' });
  return parts;
}
