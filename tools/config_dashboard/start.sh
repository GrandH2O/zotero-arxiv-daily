#!/usr/bin/env bash
# Start the local Zotero arXiv Daily configuration dashboard.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="$ROOT/.venv/bin/python"

if [[ ! -x "$PY" ]]; then
  echo "找不到 $PY。请先在仓库目录运行: uv sync --frozen" >&2
  exit 1
fi

exec "$PY" "$ROOT/tools/config_dashboard/server.py" --port "${ZAD_DASHBOARD_PORT:-8765}" "$@"
