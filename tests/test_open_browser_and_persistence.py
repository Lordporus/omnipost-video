"""Unit tests for Phase 7: open_browser.py, cookie durability, portal notify, and profile_backup."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import browser, cli, login_portal, open_browser, profile_backup


def test_open_browser_routes_local_and_vps_modes():
    with patch("scripts.open_browser.browser.ensure_chrome", return_value=True) as m_ens, patch(
        "scripts.open_browser.browser.open_tabs", return_value=None
    ), patch("scripts.open_browser.browser._port", return_value=9444), patch(
        "scripts.open_browser.browser._has_visible_chrome_window", return_value=True
    ):
        local_res = open_browser.launch_smart_browser(force_mode="local")
    assert local_res["mode"] == "local_desktop"
    assert local_res["cdp_port"] == 9444
    assert local_res["window_visible"] is True
    assert m_ens.call_args.kwargs["force_visible"] is True

    with patch(
        "scripts.open_browser.login_portal.start_portal",
        return_value={"https_url": "https://demo.trycloudflare.com/vnc.html", "vnc_password": "secret"},
    ) as m_portal:
        vps_res = open_browser.launch_smart_browser(force_mode="vps", minutes=45, notify=True)
    assert vps_res["mode"] == "vps_https_portal"
    assert vps_res["https_url"] == "https://demo.trycloudflare.com/vnc.html"
    m_portal.assert_called_once_with(minutes=45, open_tabs=True, use_tunnel=True, notify_telegram=True)


def test_profile_backup_and_restore_roundtrip(tmp_path: Path):
    prof = tmp_path / "chrome-profile"
    (prof / "Default" / "Network").mkdir(parents=True)
    (prof / "Default" / "Local Storage").mkdir(parents=True)
    (prof / "Local State").write_text('{"os_crypt": {}}', encoding="utf-8")
    (prof / "Default" / "Network" / "Cookies").write_bytes(b"sqlite-cookie-bytes")
    (prof / "Default" / "Preferences").write_text('{"profile": "ok"}', encoding="utf-8")
    (prof / "Default" / "Local Storage" / "0001.ldb").write_bytes(b"ls-bytes")

    b_dir = tmp_path / "chrome-profile.backup"
    b_res = profile_backup.backup_profile(profile_dir=prof, backup_dir=b_dir)
    assert b_res["ok"] is True
    assert "Default/Network/Cookies" in b_res["copied"]
    assert "Default/Local Storage" in b_res["copied"]

    # Simulate corruption/deletion of active profile files
    (prof / "Default" / "Network" / "Cookies").unlink()
    (prof / "Default" / "Local Storage" / "0001.ldb").unlink()

    r_res = profile_backup.restore_profile_backup(profile_dir=prof, backup_dir=b_dir)
    assert r_res["ok"] is True
    assert (prof / "Default" / "Network" / "Cookies").read_bytes() == b"sqlite-cookie-bytes"
    assert (prof / "Default" / "Local Storage" / "0001.ldb").read_bytes() == b"ls-bytes"


def test_browser_ensure_chrome_adds_password_store_basic_on_linux(tmp_path: Path, monkeypatch):
    fake_cfg = {
        "browser": {"port": 9444, "headless": False, "profile_dir": str(tmp_path / "prof")},
    }
    monkeypatch.setenv("IS_DOCKER", "1")
    captured: list[list[str]] = []

    def fake_popen(flags, **_kwargs):
        captured.append(list(flags))
        return MagicMock(pid=1234)

    with patch("scripts.browser.sys.platform", "linux"), patch("scripts.browser.alive", side_effect=[False, True]), patch(
        "scripts.browser.settings.load", return_value=fake_cfg
    ), patch("scripts.browser.settings.find_chrome", return_value=Path("/usr/bin/chromium")), patch(
        "scripts.browser.settings.profile_dir", return_value=tmp_path / "prof"
    ), patch("scripts.browser.subprocess.Popen", side_effect=fake_popen), patch(
        "scripts.browser.time.sleep"
    ), patch("scripts.browser.cleanup_ephemeral_tabs"):
        assert browser.ensure_chrome() is True

    assert captured and "--password-store=basic" in captured[0]


def test_login_portal_start_dispatches_telegram_notify_when_requested(tmp_path: Path):
    state_file = tmp_path / ".login_portal.json"
    with patch("scripts.login_portal.login_setup.open_login_tabs", return_value=[]), patch(
        "scripts.login_portal.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"
    ), patch("scripts.login_portal._spawn_detached", side_effect=[101, 102, 103, 104, 105]), patch(
        "scripts.login_portal._wait_for_tunnel_url", return_value="https://abc-test.trycloudflare.com"
    ), patch("scripts.notify_webhook.dispatch_webhook") as mock_dispatch:
        res = login_portal.start_portal(minutes=30, notify_telegram=True, state_path=state_file)

    assert res["https_url"] == "https://abc-test.trycloudflare.com/vnc.html"
    mock_dispatch.assert_called_once()
    assert "abc-test.trycloudflare.com/vnc.html" in mock_dispatch.call_args.kwargs["message"]


def test_cli_help_lists_categories_and_processes(capsys):
    import pytest
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--help"])
    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "Setup & Health:" in out
    assert "Browser & Sessions:" in out
    assert "Video Pipeline:" in out
    assert "Processes:" in out
    assert "browser open" in out


def test_browser_ensure_chrome_restarts_hidden_window_when_force_visible(tmp_path: Path):
    fake_cfg = {
        "browser": {"port": 9444, "headless": False, "profile_dir": str(tmp_path / "prof")},
    }
    with patch("scripts.browser.sys.platform", "win32"), patch(
        "scripts.browser.alive", side_effect=[True, False, True]
    ), patch("scripts.browser._has_visible_chrome_window", return_value=False), patch(
        "scripts.browser.graceful_close", return_value=True
    ) as m_close, patch("scripts.browser.settings.load", return_value=fake_cfg), patch(
        "scripts.browser.settings.find_chrome", return_value=Path("C:/Chrome/chrome.exe")
    ), patch("scripts.browser.settings.profile_dir", return_value=tmp_path / "prof"), patch(
        "scripts.browser._spawn_visible_windows", return_value=True
    ) as m_spawn, patch("scripts.browser.time.sleep"), patch("scripts.browser.cleanup_ephemeral_tabs"):
        assert browser.ensure_chrome(force_visible=True) is True

    m_close.assert_called_once()
    m_spawn.assert_called_once()
