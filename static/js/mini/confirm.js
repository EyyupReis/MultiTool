// "Indir?" screen of a whole playlist / channel: how many, how large, how long, where to.
// Nothing is downloaded before the button here is pressed.

import { enc, post } from '../api.js';
import { byId, h, setHidden, setText } from '../dom.js';
import { formatBytes } from '../format.js';
import { diskState, forecast, hours, sizeRange } from '../logic/group.js';
import { VIDEO_HEIGHTS } from '../logic/settings.js';
import { closeWindow, pickFolder, shortFolder, showScreen } from './shared.js';

const COUNTS = [10, 25, 50, 100, 250, 500, 1000];
const OUTPUTS = [['video', 'Video'], ['audio', 'Ses'], ['transcript', 'Transkript']];

export function startConfirm(job, { onAnswer }) {
  const el = {};
  for (const id of ['title', 'sub', 'count', 'size', 'time', 'watch', 'rate', 'outputs', 'quality', 'quality-row', 'limit', 'limit-row',
    'folder', 'folder-change', 'note', 'error', 'cancel', 'start']) el[id] = byId(`cf-${id}`);
  let output = job.output || 'video';
  let folder = job.folder || '';
  let busy = false;

  el.quality.replaceChildren(...VIDEO_HEIGHTS.map(o => h('option', { value: String(o.id), text: o.label })));
  el.quality.value = String(job.video_height || 0);
  if (!el.quality.value) el.quality.value = '0';
  el.limit.replaceChildren(h('option', { value: '0', text: `Hepsi (${job.count})` }),
    ...COUNTS.filter(n => n < job.count).map(n => h('option', { value: String(n), text: `İlk ${n}` })));
  el.outputs.replaceChildren(...OUTPUTS.map(([id, label]) => {
    const button = h('button', { type: 'button', dataset: { value: id }, text: label });
    button.addEventListener('click', () => { output = id; render(); });
    return button;
  }));

  function render() {
    const data = forecast(job, { output, height: Number(el.quality.value) || 0, limit: Number(el.limit.value) || 0 });
    const playlists = job.kind === 'playlists';
    const noun = playlists ? 'oynatma listesi' : job.estimate?.shorts === job.count ? 'Shorts' : 'video';
    setText(el.title, job.title || 'Liste');
    el.title.title = job.title || '';
    setText(el.sub, `${job.count} ${noun}${job.have ? ` · ${job.have} tanesi zaten inmiş, atlanacak` : ''}`);
    setText(el.count, String(data.count));
    setText(el.size, sizeRange([data.low, data.high]) || 'bilinmiyor');
    setText(el.time, data.takes ? `${data.measured ? '≈' : 'en az'} ${hours(data.takes)}` : data.measured ? '1 dk’dan az' : 'ilk indirmede ölçülür');
    setText(el.watch, data.seconds ? hours(data.seconds) : 'bilinmiyor');
    setText(el.rate, data.perHour ? `Saatte yaklaşık ${formatBytes(data.perHour)} veri` : '');
    for (const button of el.outputs.children) {
      button.setAttribute('aria-pressed', String(button.dataset.value === output));
      button.classList.toggle('active', button.dataset.value === output);
    }
    setHidden(el['quality-row'], output !== 'video');
    setHidden(el['limit-row'], el.limit.options.length < 2 || playlists);
    setText(el.folder, shortFolder(folder) || 'İndirilenler');
    el.folder.title = folder;
    const disk = diskState(data, job.free_bytes);
    const free = job.free_bytes > 0 ? `Diskte ${formatBytes(job.free_bytes)} boş` : '';
    setText(el.note, [free, disk === 'full' ? 'bu boyut sığmaz: kaliteyi düşür ya da sayıyı azalt.' : disk === 'tight' ? 'sığmayabilir.' : '']
      .filter(Boolean).join(' — '));
    el.note.dataset.disk = disk;
    el.start.disabled = busy;
    setText(el.start.querySelector('span'), playlists ? 'Hepsini indir' : `İndir (${data.count})`);
  }

  async function answer(path, body) {
    if (busy) return;
    busy = true;
    setText(el.error, '');
    render();
    try {
      await post(`/api/collections/${enc(job.id)}/${path}`, body);
      onAnswer(path === 'confirm');
    } catch (error) {
      setText(el.error, error.message || 'Başlatılamadı.');
    } finally {
      busy = false;
      render();
    }
  }

  el.quality.onchange = render;
  el.limit.onchange = render;
  el['folder-change'].onclick = async () => {
    const picked = await pickFolder(folder, 'Liste nereye kaydedilsin?').catch(() => null);
    if (picked) { folder = picked; render(); }
    else if (picked === undefined) setText(el.error, 'Bu sistemde klasör penceresi yok; gösterilen klasör kullanılacak.');
  };
  el.start.onclick = () => answer('confirm', {
    target_dir: folder, output, video_height: Number(el.quality.value) || 0, limit: Number(el.limit.value) || 0 });
  el.cancel.onclick = async () => { await answer('cancel', {}); closeWindow(); };
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !byId('screen-confirm').hidden) closeWindow();
  });
  document.title = `${job.title || 'Liste'} · indirilsin mi?`;
  showScreen('screen-confirm');
  render();
  el.start.focus();
}
