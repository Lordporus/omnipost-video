#!/usr/bin/env bash
set -euo pipefail

# 1-Line Linux VPS / macOS Installer for OmniPost Video (`omnipost` CLI)
# Usage: curl -fsSL https://raw.githubusercontent.com/Lordporus/omnipost-video/main/install.sh | bash

REPO_URL="https://github.com/Lordporus/omnipost-video.git"
if [ -f "pyproject.toml" ]; then
  TARGET_DIR="$(pwd)"
else
  TARGET_DIR="$(pwd)/omnipost-video"
  if [ ! -d "$TARGET_DIR" ]; then
    echo "[1/4] Cloning repository into $TARGET_DIR ..."
    git clone "$REPO_URL" "$TARGET_DIR"
  fi
fi
cd "$TARGET_DIR"

PYTHON_BIN="$(command -v python3 || command -v python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "ERROR: Python 3.10+ is required." >&2
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[2/4] Creating .venv ..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "[3/4] Installing dependencies & omnipost CLI ..."
.venv/bin/python -m pip install --upgrade pip setuptools wheel --quiet
.venv/bin/pip install -r requirements.txt --quiet
.venv/bin/pip install -e . --no-deps --no-build-isolation --quiet

[ ! -f "config.json" ] && [ -f "config.example.json" ] && cp config.example.json config.json
[ ! -f ".env" ] && [ -f ".env.example" ] && cp .env.example .env
if [ -d "state.json" ]; then rm -rf state.json; fi
[ ! -f "state.json" ] && echo '{"schema_version":"4.0","posts":[],"videos":[]}' > state.json

echo "[4/4] Running diagnostics (omnipost doctor) ..."
.venv/bin/omnipost doctor || true

echo ""
echo "Ready! Run:"
echo "  ./omnipost.sh           # Interactive OmniPost CLI shell (stays open)"
echo "  ./omnipost.sh --help    # View all categorized commands & processes"
echo "  On Linux VPS with Docker: docker compose up -d --build && ./omnipost.sh portal start"
