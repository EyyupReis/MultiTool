#!/usr/bin/env bash
# MultiTool masaüstü entegrasyonu: uygulama menüsü girdisi, simgeler, masaüstü kısayolu.
# Yalnızca kullanıcı hesabına (~/.local/share) yazar; sudo gerekmez.
set -euo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_PYTHON="$(command -v python3 || command -v python)"
"$INSTALL_PYTHON" - "$PROJECT_DIR" <<'PY'
import os
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(sys.argv[1]).resolve()
assets = root / 'assets'
share = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
apps = share / 'applications'
hicolor = share / 'icons/hicolor'

# Simgeler: ölçeklenebilir SVG + farklı boyutlarda PNG (paneller/menüler için keskin görünüm).
scalable = hicolor / 'scalable/apps'
scalable.mkdir(parents=True, exist_ok=True)
shutil.copyfile(assets / 'multitool.svg', scalable / 'multitool.svg')
for size in (16, 32, 48, 128, 256):
    source = assets / f'multitool-{size}.png'
    if source.is_file():
        target = hicolor / f'{size}x{size}/apps'
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target / 'multitool.png')


def desktop_arg(value):
    value = str(value).replace('%', '%%')
    # Desktop Entry Exec çift tırnak ve kendi kaçış kurallarını kullanır (kabuk sözdizimi değil).
    value = value.replace('\\', '\\\\\\\\').replace('"', '\\\\"').replace('`', '\\\\`').replace('$', '\\\\$')
    return '"' + value + '"'


start = desktop_arg(root / 'start.sh')
entry = '\n'.join([
    '[Desktop Entry]',
    'Version=1.0',
    'Type=Application',
    'Name=MultiTool',
    'GenericName=İndirme yöneticisi ve transkripsiyon',
    'Comment=Çok bağlantılı hızlı indirme ve derslerin yerel olarak yazıya dönüştürülmesi',
    f'Exec={start}',
    f'Path={root}',
    'Icon=multitool',
    'Terminal=false',
    'Categories=Network;FileTransfer;',
    'Keywords=indirme;download;idm;transkript;transcription;whisper;ders;ses;video;',
    'StartupNotify=true',
    'StartupWMClass=multitool',
    'Actions=Update;Reinstall;',
    '',
    '[Desktop Action Update]',
    'Name=Güncelle',
    f'Exec={start} --update',
    'Icon=software-update-available',
    '',
    '[Desktop Action Reinstall]',
    'Name=Temiz kurulum (verileri korur)',
    f'Exec={start} --reinstall',
    'Icon=system-software-install',
    '',
])

apps.mkdir(parents=True, exist_ok=True)
application = apps / 'multitool.desktop'
application.write_text(entry, encoding='utf-8')
application.chmod(0o755)

try:
    desktop = Path(subprocess.check_output(['xdg-user-dir', 'DESKTOP'], text=True).strip())
except (OSError, subprocess.CalledProcessError):
    desktop = Path.home() / 'Desktop'
desktop.mkdir(parents=True, exist_ok=True)
shortcut = desktop / 'MultiTool.desktop'
shortcut.write_text(entry, encoding='utf-8')
shortcut.chmod(0o755)

if shutil.which('gio'):
    subprocess.run(['gio', 'set', str(shortcut), 'metadata::trusted', 'true'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
if shutil.which('update-desktop-database'):
    subprocess.run(['update-desktop-database', str(apps)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
if shutil.which('gtk-update-icon-cache'):
    subprocess.run(['gtk-update-icon-cache', '-f', '-t', str(hicolor)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

print(f'Uygulama menüsüne eklendi: {application}')
print(f'Masaüstü kısayolu: {shortcut}')
print('Başlatmak için MultiTool simgesine çift tıklayın.')
PY

# Tek başına çalıştırıldığında tarayıcıları da MultiTool uzantısını her açılışta yükleyecek
# şekilde ayarla (setup.sh bunu kendisi yapar; --no-extension-autoload ile atlanır).
if [[ "${MULTITOOL_SKIP_EXTENSION_AUTOLOAD:-0}" != 1 && " $* " != *' --no-extension-autoload '* ]]; then
  ( cd -- "$PROJECT_DIR" && "$INSTALL_PYTHON" -m app.browser_integration configure ) \
    || printf '%s\n' 'Uyarı: uzantı otomatik yükleme ayarlanamadı; uygulamadaki adımlarla elle yükleyebilirsiniz.' >&2
fi
