#!/bin/bash
set -e

if [ -d "/app/state.json" ]; then
    echo "FATAL: /app/state.json is a directory! Run 'rm -rf state.json && touch state.json' on host." >&2
    exit 1
fi

if [ -d "/app/.env" ]; then
    echo "FATAL: /app/.env is a directory! Run 'rm -rf .env && cp .env.example .env' on host." >&2
    exit 1
fi

if [ -d "/app/browser-data" ]; then
    rm -f /app/browser-data/Singleton*
fi
if [ -n "$BROWSER_PROFILE" ] && [ -d "$BROWSER_PROFILE" ]; then
    rm -f "$BROWSER_PROFILE"/Singleton*
fi

echo "Starting virtual display Xvfb on :99..."
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
sleep 1

if [ "${ENABLE_NOVNC:-0}" = "1" ]; then
    echo "Starting fluxbox + x11vnc + noVNC on 127.0.0.1:${NOVNC_PORT:-6080}..."
    fluxbox >/dev/null 2>&1 &
    if [ -n "$VNC_PASSWORD" ]; then
        x11vnc -display :99 -forever -shared -rfbport "${VNC_PORT:-5900}" -passwd "$VNC_PASSWORD" -localhost >/dev/null 2>&1 &
    else
        x11vnc -display :99 -forever -shared -rfbport "${VNC_PORT:-5900}" -nopw -localhost >/dev/null 2>&1 &
    fi
    websockify --web=/usr/share/novnc/ "127.0.0.1:${NOVNC_PORT:-6080}" "127.0.0.1:${VNC_PORT:-5900}" >/dev/null 2>&1 &
fi

exec "$@"
