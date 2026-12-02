#!/usr/bin/env bash
# MultiTool'u bu klasördeki sürüme günceller (setup.sh ile aynı seçenekler).
set -euo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$PROJECT_DIR/setup.sh" "$@"
