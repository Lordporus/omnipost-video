"""Tests for OS/X11 Bezier cursor sync, 14-day archive pruning, caption density, and login_setup."""
from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from adapters.base import PlatformAdapter, PlatformCapabilities, PublishPayload, PublishResult
from scripts import browser, ledger, login_setup, settings, video_watcher


def test_bezier_points_reaches_target_within_bounds():
    pts = browser.bezier_points((20, 30), (420, 330), steps=12, rng=random.Random(7))
    assert len(pts) == 12
    assert pts[-1][0] in range(418, 423)
    assert pts[-1][1] in range(328, 333)
    assert all(x >= 0 and y >= 0 for x, y in pts)


def test_move_os_cursor_uses_xdotool_on_linux_and_zero_dom_eval():
    with patch("scripts.browser.sys.platform", "linux"), patch(
        "scripts.browser._is_remote", return_value=False
    ), patch("scripts.browser.shutil.which", return_value="/usr/bin/xdotool"), patch(
        "scripts.browser.subprocess.run"
    ) as mock_run:
        ok = browser.move_os_cursor(120, 240)
    assert ok is True
    mock_run.assert_called_once()
    assert mock_run.call_args[0][0] == ["/usr/bin/xdotool", "mousemove", "--sync", "120", "240"]


@pytest.mark.asyncio
async def test_human_move_and_click_dispatches_cdp_and_os_cursor_without_dom_injection():
    fake_page = MagicMock()
    fake_page.send = AsyncMock(return_value={})
    fake_page.eval = AsyncMock()

    with patch("scripts.browser.move_os_cursor", return_value=True) as mock_os:
        await browser.human_move_and_click(
            fake_page,
            300,
            400,
            start=(100, 100),
            cursor_overlay=True,
            human_pacing=False,
        )

    assert mock_os.call_count >= 2
    fake_page.eval.assert_not_called()  # zero DOM mutation / zero JS injection
    methods = [call.args[0] for call in fake_page.send.call_args_list]
    assert "Input.dispatchMouseEvent" in methods
    types = [call.kwargs["type"] for call in fake_page.send.call_args_list]
    assert "mouseMoved" in types
    assert "mousePressed" in types
    assert "mouseReleased" in types


def test_prune_old_archives_respects_14_day_retention(tmp_path: Path):
    cfg = json.loads(json.dumps(settings.DEFAULTS))
    archive_dir = tmp_path / "archived_videos"
    archive_dir.mkdir(parents=True)
    cfg["watcher"]["archive_dir"] = str(archive_dir)
    cfg["watcher"]["archive_retention_days"] = 14

    old_file = archive_dir / "old_clip.mp4"
    old_file.write_bytes(b"old")
    new_file = archive_dir / "recent_clip.mp4"
    new_file.write_bytes(b"new")

    now = time.time()
    old_mtime = now - (15 * 86400)
    new_mtime = now - (2 * 86400)
    os.utime(old_file, (old_mtime, old_mtime))
    os.utime(new_file, (new_mtime, new_mtime))

    removed = video_watcher.prune_old_archives(cfg=cfg, now_ts=now)
    assert removed == 1
    assert not old_file.exists()
    assert new_file.exists()


def test_platform_tailored_hashtag_caps_applied_per_platform(tmp_path: Path):
    class _StubAdapter(PlatformAdapter):
        def __init__(self, name: str, max_chars: int):
            self._name = name
            self._max_chars = max_chars

        @property
        def platform_name(self) -> str:
            return self._name

        @property
        def capabilities(self) -> PlatformCapabilities:
            return PlatformCapabilities(max_characters=self._max_chars, supports_video=True)

        def check_session(self) -> dict:
            return {"ok": True}

        def publish(self, payload: PublishPayload) -> PublishResult:
            return PublishResult(platform=self._name, success=True, verified=True)

        def verify(self, post_id: str | None, text_snippet: str) -> bool:
            return True

    cfg = json.loads(json.dumps(settings.DEFAULTS))
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    cfg["watcher"]["local_dir"] = str(incoming)
    cfg["watcher"]["archive_dir"] = str(tmp_path / "archived")
    cfg["watcher"]["stable_seconds"] = 0
    for p in ("threads", "youtube_studio", "facebook", "dailymotion"):
        cfg["platforms"][p]["enabled"] = False

    mp4 = incoming / "tags_test.mp4"
    mp4.write_bytes(b"mp4")
    (incoming / "tags_test.json").write_text(
        json.dumps({
            "title": "Tag Density Check",
            "caption": "Short review",
            "hashtags": ["#one", "#two", "#three", "#four", "#five"],
        }),
        encoding="utf-8",
    )
    state_file = tmp_path / "state.json"
    video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    entry = ledger.load_state(state_file)["videos"][0]

    captured_tags: dict[str, list[str]] = {}

    def fake_worker(adapter, payload, timeout):
        captured_tags[adapter.platform_name] = list(payload.extra_metadata["hashtags"])
        return PublishResult(platform=adapter.platform_name, success=True, verified=True)

    adapters = [_StubAdapter("x", 275), _StubAdapter("instagram", 2100)]
    with patch("scripts.settings.get_active_adapters", return_value=adapters), patch(
        "scripts.video_watcher._dispatch_worker", side_effect=fake_worker
    ), patch("scripts.notify.notify_publish"):
        video_watcher.process_video(entry, cfg=cfg, state_path=state_file, retry_delay_seconds=0)

    assert len(captured_tags["x"]) == 3
    assert len(captured_tags["instagram"]) == 5


def test_login_setup_checks_all_integrations():
    mock_adapter = MagicMock()
    mock_adapter.platform_name = "dailymotion"
    mock_adapter.check_session.return_value = {"ok": True, "platform": "dailymotion", "handle": "creator"}

    cfg = json.loads(json.dumps(settings.DEFAULTS))
    cfg["watcher"]["google_drive"]["enabled"] = False

    with patch("scripts.settings.get_active_adapters", return_value=[mock_adapter]):
        report = login_setup.check_all_integrations(cfg=cfg, test_telegram=False)

    assert report["platforms"]["dailymotion"]["ok"] is True
    assert report["google_drive"]["ok"] is True
