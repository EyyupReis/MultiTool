// First-run nudge on the downloads view ("Tarayıcı uzantısı henüz ekli değil — Şimdi ekle")
// plus the small extension dot in the sidebar health box. Both follow emit('extension', ext).

import { byId, setHidden, setText } from '../dom.js';
import { ext, runInstallFlow } from '../extension.js';
import { BANNER_DISMISS_KEY, installedBrowsers, shouldNudge, subjectName, withSuffix } from '../logic/extension.js';
import { on } from '../state.js';

function dismissed() {
  try { return window.localStorage.getItem(BANNER_DISMISS_KEY) === '1'; } catch { return false; }
}

function rememberDismiss() {
  try { window.localStorage.setItem(BANNER_DISMISS_KEY, '1'); } catch { /* private mode: hide for this session only */ }
}

let closedThisSession = false;

function renderBanner() {
  const banner = byId('ext-banner');
  const busy = Boolean(ext.busy);
  // Keep the banner up while its own flow is running so the progress stays visible.
  const show = !closedThisSession && (busy ? !banner.hidden : shouldNudge(ext.status, dismissed()));
  setHidden(banner, !show);
  if (!show) return;
  const name = subjectName(ext.status);
  setText(byId('ext-banner-title'), name ? `Tarayıcı uzantısı henüz ${withSuffix(name, 'dat')} ekli değil` : 'Tarayıcı uzantısı henüz ekli değil');
  const button = byId('ext-banner-add');
  button.disabled = busy;
  setText(byId('ext-banner-label'), ext.busy === 'restarting' ? 'Yeniden başlatılıyor…' : busy ? 'Ekleniyor…' : 'Şimdi ekle');
}

function renderSidebarDot() {
  const dot = byId('ext-mini');
  const link = dot?.closest('a');
  if (!dot) return;
  const browsers = installedBrowsers(ext.status);
  let tone = 'pending';
  let title = 'Tarayıcı uzantısı: denetleniyor';
  if (ext.status) {
    if (browsers.some(b => b.loaded === true || (b.loaded === null && b.running && ext.restarted.has(b.id)))) { tone = 'ok'; title = 'Tarayıcı uzantısı: yüklü'; }
    else if (browsers.some(b => b.autoload_configured)) { tone = 'warn'; title = 'Tarayıcı uzantısı: tarayıcı yeniden açılınca etkinleşir'; }
    else { tone = 'bad'; title = 'Tarayıcı uzantısı: ekli değil — eklemek için tıkla'; }
  } else if (ext.statusError) {
    tone = 'pending';
    title = 'Tarayıcı uzantısı: durum alınamadı';
  }
  dot.dataset.state = tone;
  if (link) link.title = title;
}

export function initExtensionBanner({ navigate }) {
  byId('ext-banner-add').addEventListener('click', async () => {
    const outcome = await runInstallFlow();
    if (outcome === 'failed') navigate({ view: 'settings' });
  });
  byId('ext-banner-close').addEventListener('click', () => {
    closedThisSession = true;
    rememberDismiss();
    renderBanner();
  });
  on('extension', () => {
    renderBanner();
    renderSidebarDot();
  });
  renderBanner();
  renderSidebarDot();
}
