#!/usr/bin/env bash
# MultiTool 3.0.0 kurucusu (Arch Linux).
# Bu sürümü kurar/günceller; --reinstall yalnızca Python ortamını yeniden kurar.
# Ders geçmişi, indirmeler, ayarlar ve model önbelleği hiçbir durumda silinmez.
#
# Ağ: uv, HTTP_PROXY / HTTPS_PROXY / NO_PROXY ortam değişkenlerine uyar.
#   Örnek: HTTPS_PROXY=http://vekil:port bash setup.sh
set -euo pipefail

VERSION='3.0.0'
PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd -- "$PROJECT_DIR"

REINSTALL=0
NO_BROWSER=0
OFFLINE=0
EXTENSION_AUTOLOAD=1
for argument in "$@"; do
  case "$argument" in
    --reinstall) REINSTALL=1 ;;
    --no-browser) NO_BROWSER=1 ;;
    --offline) OFFLINE=1 ;;
    --no-extension-autoload) EXTENSION_AUTOLOAD=0 ;;
    --help|-h)
      printf '%s\n' \
        'Kullanım: bash setup.sh [--reinstall] [--offline] [--no-browser] [--no-extension-autoload]' \
        '' \
        'Varsayılan: bu sürümü kur/güncelle ve uygulamayı yeniden başlat.' \
        '--reinstall : Python ortamını (.venv) sıfırdan kur; geçmiş, indirmeler ve modeller korunur.' \
        '--offline   : paketleri yalnızca uv önbelleğinden kur (internet kullanma).' \
        '--no-browser: pencere açmadan yalnızca sunucuyu başlat.' \
        '--no-extension-autoload: tarayıcıların MultiTool uzantısını her açılışta yüklemesini ayarlama.' \
        '' \
        'Vekil sunucu (proxy) gerekiyorsa HTTPS_PROXY / HTTP_PROXY değişkenleri kullanılır.'
      exit 0 ;;
    *) printf 'Bilinmeyen seçenek: %s\n' "$argument" >&2; exit 2 ;;
  esac
done

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mUyarı:\033[0m %s\n' "$*" >&2; }

command -v uv >/dev/null || { printf '%s\n' 'uv bulunamadı. Arch Linux üzerinde: sudo pacman -S uv' >&2; exit 1; }
command -v ffmpeg >/dev/null || { printf '%s\n' 'FFmpeg bulunamadı. Arch Linux üzerinde: sudo pacman -S ffmpeg' >&2; exit 1; }
INSTALL_PYTHON="$(command -v python3 || command -v python)"

# Bazı korumalı oturumlar (sandbox) yerel soket açmayı engeller; o durumda
# uygulama sunucusu çalışamaz. Mevcut ortama dokunmadan önce bunu denetle.
"$INSTALL_PYTHON" - <<'PY'
import socket
import sys
try:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM):
        pass
except OSError as exc:
    print('Bu oturum yerel uygulama sunucusu için soket açamıyor. Kurucuyu normal masaüstü terminalinde çalıştırın.', file=sys.stderr)
    print(str(exc), file=sys.stderr)
    raise SystemExit(1)
PY

mkdir -p .install
exec 9>.install/setup.lock
flock -n 9 || { printf '%s\n' 'Başka bir MultiTool kurucusu çalışıyor.' >&2; exit 1; }

ROLLBACK_DIR=''
RESTORE_NEEDED=0
on_exit() {
  local result=$?
  trap - EXIT
  if (( result != 0 )); then
    if (( RESTORE_NEEDED == 1 )); then
      rm -rf -- "$PROJECT_DIR/.venv"
      mv -- "$ROLLBACK_DIR" "$PROJECT_DIR/.venv"
      printf '%s\n' 'Önceki Python ortamı geri yüklendi.' >&2
    fi
    printf '\n%s\n' 'Kurulum tamamlanamadı. Hata yukarıda gösterildi. Ders geçmişiniz, indirmeleriniz ve modelleriniz değiştirilmedi.' >&2
    if [[ -t 0 ]]; then read -r -p 'Kapatmak için Enter… ' _ || true; fi
  fi
  exit "$result"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

REQUIRED_IMPORTS='import fastapi, uvicorn, multipart, httpx, faster_whisper, yt_dlp'
runtime_ready() {
  [[ -x .venv/bin/python ]] && .venv/bin/python -c "$REQUIRED_IMPORTS" >/dev/null 2>&1
}

# uv.lock, pyproject.toml ile aynı bağımlılıkları mı kilitliyor? (Yalnızca sürüm
# numarası değiştiyse kilit dosyası yine de güvenle kullanılabilir.)
lock_matches_dependencies() {
  "$INSTALL_PYTHON" - <<'PY'
import re
import sys
import tomllib
from pathlib import Path

def norm_name(name):
    return re.sub(r'[-_.]+', '-', name).lower()

def norm_spec(spec):
    return ','.join(sorted(part.strip() for part in spec.replace(' ', '').split(',') if part.strip()))

try:
    project = tomllib.loads(Path('pyproject.toml').read_text(encoding='utf-8'))['project']
    lock = tomllib.loads(Path('uv.lock').read_text(encoding='utf-8'))
    wanted = set()
    for requirement in project.get('dependencies', []):
        match = re.match(r'^\s*([A-Za-z0-9._-]+)\s*(.*)$', requirement)
        wanted.add((norm_name(match.group(1)), norm_spec(match.group(2))))
    root = next(p for p in lock.get('package', []) if norm_name(p['name']) == norm_name(project['name']))
    locked = {(norm_name(r['name']), norm_spec(r.get('specifier', ''))) for r in root.get('metadata', {}).get('requires-dist', [])}
except Exception as exc:  # okunamayan kilit dosyası = eşleşmiyor
    print(f'uv.lock denetlenemedi: {exc}', file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(0 if wanted == locked else 1)
PY
}

if [[ -x .venv/bin/python ]]; then .venv/bin/python launch.py --stop; fi
if (( REINSTALL == 1 )) && [[ -d .venv ]]; then
  ROLLBACK_DIR="$PROJECT_DIR/.venv.rollback.$(date +%s).$$"
  mv -- "$PROJECT_DIR/.venv" "$ROLLBACK_DIR"
  RESTORE_NEEDED=1
fi

say "MultiTool $VERSION kuruluyor. Ders geçmişi, indirmeler ve model önbelleği korunur."

SYNC_EXTRA=()
if (( OFFLINE == 1 )); then SYNC_EXTRA+=(--offline); fi

say 'Python paketleri eşitleniyor (uv sync)…'
sync_status=0
uv sync --locked "${SYNC_EXTRA[@]}" || sync_status=$?

if (( sync_status != 0 )); then
  # Kilit dosyası yalnızca sürüm numarası yüzünden eskimiş olabilir ya da ağ
  # yoktur. Bağımlılıklar aynıysa kilidi doğrulamadan (--frozen) kur.
  if lock_matches_dependencies; then
    warn 'uv.lock doğrulanamadı; bağımlılıklar değişmediği için kilitli sürümlerle (--frozen) yeniden deneniyor.'
    frozen_status=0
    uv sync --frozen "${SYNC_EXTRA[@]}" || frozen_status=$?
    if (( frozen_status == 0 )); then sync_status=0; fi
  else
    warn 'pyproject.toml bağımlılıkları uv.lock ile uyuşmuyor. Geliştiriciyseniz "uv lock" çalıştırın.'
  fi
fi

if (( sync_status != 0 )); then
  if runtime_ready; then
    warn 'Paketler güncellenemedi (internet/vekil sunucu?). Mevcut Python ortamı gerekli paketleri içerdiği için kuruluma devam ediliyor.'
    warn 'Vekil sunucu gerekiyorsa: HTTPS_PROXY=http://adres:port bash setup.sh'
  else
    printf '%s\n' 'Python paketleri kurulamadı. İnternet bağlantınızı (gerekirse HTTPS_PROXY) kontrol edin.' >&2
    exit "$sync_status"
  fi
fi

.venv/bin/python launch.py --stop

say 'Bağımlılıklar denetleniyor…'
.venv/bin/python -c "$REQUIRED_IMPORTS"

say 'Testler çalıştırılıyor…'
.venv/bin/python -m unittest discover -s tests

# Uzantı testleri isteğe bağlıdır: Node.js yoksa ya da başarısız olursa kurulum durmaz.
if command -v node >/dev/null && compgen -G 'browser-extension/tests/*.test.js' >/dev/null; then
  say 'Uzantı testleri çalıştırılıyor (isteğe bağlı)…'
  if ! node --test browser-extension/tests/*.test.js >.install/extension-tests.log 2>&1; then
    warn "Uzantı testleri başarısız oldu; ayrıntı: $PROJECT_DIR/.install/extension-tests.log"
  fi
fi

say 'Masaüstü girdisi ve simge kuruluyor…'
MULTITOOL_SKIP_EXTENSION_AUTOLOAD=1 bash install.sh

say 'Tarayıcı köprüsü (native messaging) kuruluyor…'
.venv/bin/python tools/install_native_host.py

if (( EXTENSION_AUTOLOAD == 1 )); then
  # Tarayıcının uygulama girdisi ve komutu (yalnızca kullanıcı hesabında) uzantıyı her
  # açılışta yükleyecek şekilde ayarlanır. Başarısız olursa kurulum durmaz.
  say 'Tarayıcı uzantısı otomatik yükleme için ayarlanıyor…'
  if ! .venv/bin/python -m app.browser_integration configure; then
    warn 'Uzantı otomatik yükleme ayarlanamadı. Uygulamadaki uzantı sayfasındaki adımlarla elle yükleyebilirsiniz.'
  fi
fi

say 'MultiTool başlatılıyor…'
if (( NO_BROWSER == 1 )); then
  .venv/bin/python launch.py --no-browser
else
  .venv/bin/python launch.py
fi

.venv/bin/python tools/cleanup_legacy.py --after-restart
RESTORE_NEEDED=0
if [[ -n "$ROLLBACK_DIR" ]]; then rm -rf -- "$ROLLBACK_DIR"; fi
say "MultiTool $VERSION kuruldu ve başlatıldı."
