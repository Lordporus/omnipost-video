#!/usr/bin/env bash
set -euo pipefail
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -x "$REPO_DIR/.venv/bin/python" ]; then
  exec "$REPO_DIR/.venv/bin/python" "$REPO_DIR/scripts/cli.py" "$@"
fi
exec python3 "$REPO_DIR/scripts/cli.py" "$@"
