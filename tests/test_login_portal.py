"""Tests for on-demand password-protected noVNC + Cloudflare Quick Tunnel login portal."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from scripts import login_portal


def test_generate_vnc_password_length_and_charset():
    pw = login_portal.generate_vnc_password(12)
    assert len(pw) == 12
    assert pw.isalnum()


def test_start_status_and_stop_portal(tmp_path: Path):
    state_file = tmp_path / ".login_portal.json"
    tunnel_log = tmp_path / "tunnel.log"
    tunnel_log.write_text(
        "INF | Your quick Tunnel has been created! Visit it at: https://fast-cat-123.trycloudflare.com\n",
        encoding="utf-8",
    )

    spawned: list[list[str]] = []
    next_pid = 1000

    def fake_spawn(cmd, *, log_file=None, env=None):
        nonlocal next_pid
        next_pid += 1
        spawned.append(cmd)
        return next_pid

    def fake_which(name: str):
        return f"/usr/bin/{name}" if name in ("x11vnc", "websockify", "fluxbox", "cloudflared") else None

    with patch("scripts.login_portal.TUNNEL_LOG_PATH", tunnel_log), patch(
        "scripts.login_portal.shutil.which", side_effect=fake_which
    ), patch("scripts.login_portal._spawn_detached", side_effect=fake_spawn), patch(
        "scripts.login_portal.login_setup.open_login_tabs", return_value=["https://x.com/i/flow/login"]
    ) as mock_tabs, patch.dict("os.environ", {"VNC_PASSWORD": ""}, clear=False):
        res = login_portal.start_portal(minutes=30, state_path=state_file)

    mock_tabs.assert_called_once()
    assert res["https_url"] == "https://fast-cat-123.trycloudflare.com/vnc.html"
    assert res["local_url"] == "http://127.0.0.1:6080/vnc.html"
    assert res["expires_in_minutes"] == 30
    assert len(res["vnc_password"]) == 12
    assert state_file.exists()

    # Verify websockify binds strictly to 127.0.0.1 and x11vnc uses -localhost + -passwd
    x11_cmd = next(c for c in spawned if "x11vnc" in c[0])
    assert "-localhost" in x11_cmd
    assert "-passwd" in x11_cmd
    ws_cmd = next(c for c in spawned if "websockify" in c[0])
    assert "127.0.0.1:6080" in ws_cmd

    with patch("scripts.login_portal._is_pid_alive", return_value=True):
        st = login_portal.status_portal(state_path=state_file)
        assert st["active"] is True
        assert st["https_url"] == "https://fast-cat-123.trycloudflare.com/vnc.html"

    with patch("scripts.login_portal._is_pid_alive", return_value=True), patch(
        "scripts.login_portal._kill_pid", return_value=True
    ) as mock_kill:
        stopped = login_portal.stop_portal(state_path=state_file)

    assert stopped["stopped"] is True
    assert stopped["was_active"] is True
    assert mock_kill.call_count == 4
    assert not state_file.exists()
