// Row actions for the downloads list: primary/secondary buttons and the "⋯" menu.
// Talks to /api/downloads/{id}/… and hands updated records back to the list.

import { del, enc, patch, post } from '../api.js';
import { copyText } from '../dom.js';
import { openChecksumDialog } from '../components/checksum-dialog.js';
import { confirmDialog, promptDialog } from '../components/dialogs.js';
import { pickFolder } from '../components/folder-picker.js';
import { toast, toastError } from '../components/toast.js';
import { UNFINISHED_STATUSES, displayName, menuGroups, normalizeUrl } from '../logic/downloads.js';
import { clampInt } from '../logic/settings.js';

export const ACTION_META = {
  pause: { label: 'Duraklat', icon: 'pause' },
  resume: { label: 'Devam et', icon: 'play' },
  folder: { label: 'Klasör seç ve başlat…', icon: 'folder' },
  'list-pause': { label: 'Tüm listeyi duraklat', icon: 'pause' },
  'list-resume': { label: 'Tüm listeyi sürdür', icon: 'play' },
  'list-cancel': { label: 'Tüm listeyi iptal et…', icon: 'x' },
  retry: { label: 'Yeniden dene', icon: 'retry' },
  window: { label: 'Pencereyi göster', icon: 'window' },
  open: { label: 'Dosyayı aç', icon: 'open' },
  reveal: { label: 'Klasörde göster', icon: 'folder' },
  rename: { label: 'Yeniden adlandır…', icon: 'edit' },
  checksum: { label: 'Sağlama değeri…', icon: 'hash' },
  'move-top': { label: 'Sırada en üste', icon: 'arrow-top' },
  'move-up': { label: 'Sırada yukarı', icon: 'arrow-up' },
  'move-down': { label: 'Sırada aşağı', icon: 'arrow-down' },
  'move-bottom': { label: 'Sırada en alta', icon: 'arrow-bottom' },
  limit: { label: 'Hız sınırı…', icon: 'gauge' },
  refresh: { label: 'Adresi yenile…', icon: 'link' },
  copy: { label: 'Bağlantıyı kopyala', icon: 'copy' },
  cancel: { label: 'İptal et', icon: 'x' },
  remove: { label: 'Listeden kaldır…', icon: 'trash' },
};

/** Label tweaks that depend on the record (e.g. queued items "start now"). */
export function actionLabel(action, record) {
  if (action === 'resume' && record?.awaiting_folder) return 'Varsayılan klasöre indir';
  if (action === 'resume' && record?.in_queue) return 'Şimdi başlat';
  if (action === 'folder' && !record?.awaiting_folder) return 'Kaydedilecek yeri değiştir…';
  if (action === 'limit' && Number(record?.speed_limit_kbps) > 0) return `Hız sınırı (${record.speed_limit_kbps} KB/sn)…`;
  return ACTION_META[action]?.label || action;
}

let list = { replaceRecord: () => {}, removeLocal: () => {}, refreshSoon: () => {} };

/** Wire the list callbacks: {replaceRecord(record), removeLocal(id), refreshSoon()}. */
export function initRowActions(callbacks) {
  list = { ...list, ...callbacks };
}

const base = record => `/api/downloads/${enc(record.id)}`;

export async function runAction(record, action) {
  try {
    switch (action) {
      case 'list-pause':
      case 'list-resume':
      case 'list-cancel':
        await runOnList(record, action.slice(5));
        break;
      case 'resume':
        // Waiting for a folder: choosing the default one is an explicit choice too.
        list.replaceRecord(await post(...(record.awaiting_folder
          ? [`${base(record)}/folder`, { target_dir: '', start: true }] : [`${base(record)}/resume`])));
        break;
      case 'pause':
      case 'cancel':
      case 'retry':
        list.replaceRecord(await post(`${base(record)}/${action}`));
        break;
      case 'open':
      case 'reveal':
      case 'window':
        await post(`${base(record)}/${action}`);
        break;
      case 'move-top':
      case 'move-up':
      case 'move-down':
      case 'move-bottom':
        list.replaceRecord(await post(`${base(record)}/move`, { to: action.slice(5) }));
        break;
      case 'copy':
        toast(await copyText(record.url) ? 'Bağlantı panoya kopyalandı.' : 'Panoya erişilemedi.', { type: 'success' });
        return;
      case 'rename':
        await rename(record);
        break;
      case 'folder':
        await chooseFolder(record);
        break;
      case 'limit':
        await limit(record);
        break;
      case 'checksum':
        openChecksumDialog(record);
        return;
      case 'refresh':
        await refreshAddress(record);
        break;
      case 'remove':
        await removeRecord(record);
        return;
      default:
        return;
    }
  } catch (error) {
    toastError(error);
  }
  list.refreshSoon();
}

/** Pause / resume / cancel every download of the record's playlist or channel. */
async function runOnList(record, action) {
  const { id, title } = record.group || {};
  if (!id) return;
  if (action === 'cancel') {
    const { ok } = await confirmDialog({ title: 'Tüm liste iptal edilsin mi?', danger: true, confirmLabel: 'Listeyi iptal et',
      message: `${title || 'Liste'} · bitmemiş bütün indirmeler iptal edilir; tamamlanan dosyalar kalır.` });
    if (!ok) return;
  }
  const result = await post(`/api/downloads/groups/${enc(id)}/${action}`);
  const done = { pause: 'duraklatıldı', resume: 'sürdürülüyor', cancel: 'iptal edildi' }[action];
  toast(result.changed ? `${result.changed} indirme ${done}.` : 'Değişecek indirme yok.', { type: 'success' });
}

export async function removeRecord(record) {
  const hasFile = Boolean(record.saved_path) || Number(record.downloaded_bytes) > 0;
  const { ok, checked } = await confirmDialog({
    title: 'İndirme kaldırılsın mı?',
    message: displayName(record),
    checkbox: hasFile ? 'Dosyayı da sil' : '',
    confirmLabel: 'Kaldır',
    danger: true,
  });
  if (!ok) return;
  try {
    await del(`${base(record)}?delete_file=${checked ? 'true' : 'false'}`);
    list.removeLocal(record.id);
    toast(checked ? 'İndirme ve dosyası silindi.' : 'İndirme listeden kaldırıldı.');
  } catch (error) {
    toastError(error);
  }
}

/** Pick where this download is saved; an awaiting download starts only after this. */
async function chooseFolder(record) {
  const path = await pickFolder(record.target_dir || '', 'Nereye kaydedilsin?');
  let target = path;
  if (path === undefined) {
    target = await promptDialog({ title: 'Kaydedilecek yer', label: 'Klasör yolu', value: record.target_dir || '',
      confirmLabel: 'Kaydet ve başlat' });
  }
  if (!target) return;
  const start = record.awaiting_folder || record.status === 'paused' || record.status === 'failed';
  list.replaceRecord(await post(`${base(record)}/folder`, { target_dir: target, start }));
  toast(start ? 'İndirme seçilen klasöre başlıyor.' : 'Kaydedilecek yer değiştirildi.', { type: 'success' });
}

async function rename(record) {
  const name = await promptDialog({
    title: 'Yeniden adlandır',
    label: 'Dosya adı',
    value: displayName(record),
    message: record.status === 'completed' ? 'Dosya diskte de yeniden adlandırılır.' : '',
    confirmLabel: 'Kaydet',
  });
  if (name === null || !name || name === displayName(record)) return;
  if (/[\\/]/.test(name)) {
    toast('Dosya adında / ya da \\ olamaz.', { type: 'error' });
    return;
  }
  list.replaceRecord(await patch(base(record), { filename: name }));
  toast('Dosya adı değiştirildi.', { type: 'success' });
}

async function limit(record) {
  const current = Math.max(0, Number(record.speed_limit_kbps) || 0);
  const value = await promptDialog({
    title: 'Hız sınırı',
    label: 'Bu indirme için en yüksek hız',
    message: `${displayName(record)} · 0 = sınırsız. Değişiklik hemen uygulanır.`,
    value: String(current),
    inputMode: 'numeric',
    suffix: 'KB/sn',
    confirmLabel: 'Uygula',
    maxLength: 9,
  });
  if (value === null) return;
  const kbps = clampInt(value.replace(/\s/g, ''), 0, 10000000, current);
  list.replaceRecord(await post(`${base(record)}/limit`, { speed_limit_kbps: kbps }));
  toast(kbps ? `Hız sınırı: ${kbps} KB/sn.` : 'Hız sınırı kaldırıldı.', { type: 'success' });
}

/**
 * Expired links: the app window cannot open the page itself, so copy the page address and
 * explain; the extension re-links a re-started browser download automatically. A new direct
 * address can also be pasted here (POST /refresh).
 */
async function refreshAddress(record) {
  const page = record.page_url || record.url;
  const copied = page ? await copyText(page) : false;
  const answer = await promptDialog({
    title: 'Adresi yenile',
    message: `${copied ? 'Sayfa adresi panoya kopyalandı. ' : ''}Sayfada indirmeyi yeniden başlat; uzantı adresi otomatik yeniler ve indirme kaldığı yerden sürer. Yeni doğrudan adresi biliyorsan aşağıya yapıştırabilirsin.`,
    label: 'Yeni adres (isteğe bağlı)',
    placeholder: 'https://…',
    inputMode: 'url',
    confirmLabel: 'Yenile',
    maxLength: 4000,
  });
  if (!answer) return;
  const url = normalizeUrl(answer);
  if (!url) {
    toast('Geçerli bir http(s) adresi gir.', { type: 'error' });
    return;
  }
  try {
    list.replaceRecord(await post(`${base(record)}/refresh`, { url }));
    toast('Adres yenilendi; indirme kaldığı yerden sürüyor.', { type: 'success' });
  } catch (error) {
    if (error.status === 409) toast('Yeni adresteki dosya farklı görünüyor (boyut uyuşmuyor). Doğru bağlantıyı kopyaladığından emin ol.', { type: 'error' });
    else throw error;
  }
}

export function menuEntries(record) {
  const groups = menuGroups(record);
  return groups.flatMap((group, index) => [
    ...(index > 0 ? ['separator'] : []),
    ...group.map(action => ({
      label: actionLabel(action, record),
      icon: ACTION_META[action].icon,
      danger: action === 'remove',
      onSelect: () => runAction(record, action),
    })),
  ]);
}

export function primaryAction(record) {
  if (record.awaiting_folder && record.status === 'paused') return 'folder';
  switch (record.status) {
    case 'paused': return 'resume';
    case 'failed': case 'cancelled': return 'retry';
    case 'completed': return 'open';
    case 'merging': return null;
    default: return 'pause';
  }
}

export function secondaryAction(record) {
  if (record.status === 'completed') return 'reveal';
  if (UNFINISHED_STATUSES.has(record.status)) return 'cancel';
  return 'remove';
}
