#!/bin/bash
set -e

# OmniPost Video VPS Runner with Xvfb + optional noVNC for 1-time manual browser login

export DISPLAY=:99
export IS_LINUX=1

if ! pgrep -f "Xvfb :99" > /dev/null 2>&1 && [ ! -e "/tmp/.X11-unix/X99" ] && [ ! -e "/tmp/.X99-lock" ]; then
    echo "Starting virtual display Xvfb on :99 in background..."
    Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
    sleep 1
else
    echo "Xvfb display :99 is already active."
fi

if [ "${ENABLE_NOVNC:-0}" = "1" ] && ! pgrep -f "websockify" > /dev/null 2>&1; then
    if command -v x11vnc >/dev/null 2>&1 && command -v websockify >/dev/null 2>&1; then
        echo "Starting x11vnc + noVNC on 127.0.0.1:${NOVNC_PORT:-6080}..."
        command -v fluxbox >/dev/null 2>&1 && fluxbox >/dev/null 2>&1 &
        x11vnc -display :99 -forever -shared -rfbport "${VNC_PORT:-5900}" -nopw -localhost >/dev/null 2>&1 &
        websockify --web=/usr/share/novnc/ "127.0.0.1:${NOVNC_PORT:-6080}" "127.0.0.1:${VNC_PORT:-5900}" >/dev/null 2>&1 &
    fi
fi

if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
elif [ -f "/opt/omnipost-video/.venv/bin/activate" ]; then
    source /opt/omnipost-video/.venv/bin/activate
fi

exec python scripts/video_watcher.py watch "$@"
