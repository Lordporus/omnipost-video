#!/bin/bash
set -e

# OmniPost Video VPS Provisioning Script (Ubuntu / Debian)
# Includes Chromium, Xvfb, x11vnc + noVNC for one-time manual CDP login.

if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root (e.g. sudo bash scripts/deploy_vps.sh)." >&2
    exit 1
fi

apt-get update -y
apt-get install -y \
    python3 \
    python3-pip \
    python3-venv \
    chromium \
    xvfb \
    fluxbox \
    x11vnc \
    novnc \
    websockify \
    xdotool \
    ca-certificates \
    fonts-liberation \
    fonts-noto-color-emoji \
    curl \
    git

if ! command -v cloudflared >/dev/null 2>&1; then
    ARCH="$(dpkg --print-architecture)"
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}" -o /usr/local/bin/cloudflared
    chmod +x /usr/local/bin/cloudflared
fi

INSTALL_DIR="/opt/omnipost-video"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "${SCRIPT_DIR}" != "${INSTALL_DIR}" ]; then
    mkdir -p "${INSTALL_DIR}"
    cp -r "${SCRIPT_DIR}/." "${INSTALL_DIR}/"
fi

cd "${INSTALL_DIR}"
chmod +x scripts/run_vps.sh scripts/deploy_vps.sh scripts/docker-entrypoint.sh

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

mkdir -p incoming_videos archived_videos credentials shots

if [ ! -f config.json ]; then
    cp config.example.json config.json
    echo "Created config.json from config.example.json — edit it before starting."
fi
if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example — edit credentials before starting."
fi

cp systemd/omnipost-video.service /etc/systemd/system/omnipost-video.service
systemctl daemon-reload
systemctl enable omnipost-video.service
systemctl restart omnipost-video.service

echo "OmniPost Video VPS provisioning complete! Start on-demand login portal via: python scripts/login_portal.py start"
systemctl status omnipost-video.service --no-pager || true
