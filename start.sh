#!/usr/bin/env bash
# MultiTool 3.0 başlatıcısı: ortam hazırsa uygulamayı açar, değilse kurucuyu
# bir terminalde çalıştırır. --update / --reinstall kurucuya yönlendirilir.
set -euo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
REQUIRED_IMPORTS='import fastapi, uvicorn, multipart, httpx, faster_whisper, yt_dlp'
SETUP_ARGS=()
if [[ "${1:-}" == '--update' ]]; then
  shift
  SETUP_ARGS=("$@")
elif [[ "${1:-}" == '--reinstall' ]]; then
  SETUP_ARGS=("$@")
elif [[ -x "$PYTHON" ]] && "$PYTHON" -c "$REQUIRED_IMPORTS" >/dev/null 2>&1; then
  exec "$PYTHON" "$PROJECT_DIR/launch.py" "$@"
fi

SETUP=(bash "$PROJECT_DIR/setup.sh" "${SETUP_ARGS[@]}")
MESSAGE='MultiTool bağımlılıkları henüz kurulmamış. Kurulum için internet bağlantısı gerekir (gerekirse HTTPS_PROXY ayarlayın). Açılan terminaldeki kurulum sonucunu kontrol edin.'
HINT="Terminalde çalıştırın: bash $PROJECT_DIR/setup.sh"
if [[ "${1:-}" == '--no-browser' || "${1:-}" == '--stop' ]]; then
  printf '%s\n' "$MESSAGE" "$HINT" >&2
  exit 1
fi
if command -v konsole >/dev/null; then
  exec konsole --hold -e "${SETUP[@]}"
elif command -v kitty >/dev/null; then
  exec kitty --hold "${SETUP[@]}"
elif command -v alacritty >/dev/null; then
  exec alacritty --hold -e "${SETUP[@]}"
elif command -v ghostty >/dev/null; then
  exec ghostty --wait-after-command=true -e "${SETUP[@]}"
elif command -v xfce4-terminal >/dev/null; then
  exec xfce4-terminal --hold -x "${SETUP[@]}"
elif command -v gnome-terminal >/dev/null; then
  exec gnome-terminal -- "${SETUP[@]}"
elif command -v xterm >/dev/null; then
  exec xterm -hold -e "${SETUP[@]}"
elif command -v foot >/dev/null; then
  exec foot --hold "${SETUP[@]}"
elif command -v zenity >/dev/null; then
  exec zenity --error --title='MultiTool kurulumu eksik' --text="$MESSAGE\n\n$HINT"
elif command -v kdialog >/dev/null; then
  exec kdialog --error "$MESSAGE

$HINT" --title 'MultiTool kurulumu eksik'
else
  printf '%s\n' "$MESSAGE" "$HINT" >&2
  exit 1
fi
