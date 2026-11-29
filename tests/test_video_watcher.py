"""Tests for dual video watcher, metadata/CTA resolver, per-platform retry, and archive/delete."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from adapters.base import PlatformAdapter, PlatformCapabilities, PublishPayload, PublishResult
from scripts import ledger, settings, video_watcher


class _DummyAdapter(PlatformAdapter):
    def __init__(self, name: str, max_chars: int = 280):
        self._name = name
        self._max_chars = max_chars

    @property
    def platform_name(self) -> str:
        return self._name

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(max_characters=self._max_chars, supports_video=True)

    def check_session(self) -> dict:
        return {"ok": True, "platform": self._name}

    def publish(self, payload: PublishPayload) -> PublishResult:
        return PublishResult(platform=self._name, success=True, verified=True)

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        return True


def _make_cfg(tmp_path: Path, post_action: str = "archive") -> dict:
    cfg = json.loads(json.dumps(settings.DEFAULTS))
    cfg["watcher"]["local_dir"] = str(tmp_path / "incoming")
    cfg["watcher"]["archive_dir"] = str(tmp_path / "archived")
    cfg["watcher"]["post_action"] = post_action
    cfg["watcher"]["stable_seconds"] = 0
    cfg["publish"]["max_retries"] = 3
    return cfg


def test_sidecar_json_and_cta_preserved_under_x_limit(tmp_path: Path):
    mp4 = tmp_path / "my_clip.mp4"
    mp4.write_bytes(b"fake-mp4-data")
    sidecar = tmp_path / "my_clip.json"
    sidecar.write_text(
        json.dumps({
            "title": "Top 3 Affiliate Tools",
            "caption": "Here is a very detailed breakdown of the best workflow tools " * 10,
            "hashtags": ["affiliate", "#saas", "growth"],
        }),
        encoding="utf-8",
    )

    cfg = _make_cfg(tmp_path)
    meta = video_watcher.resolve_video_metadata(mp4, cfg=cfg)
    assert meta["source"] == "sidecar_json"
    assert meta["title"] == "Top 3 Affiliate Tools"
    assert settings.DEFAULT_CTA in meta["full_caption"]

    # Ensure CTA survives aggressive trimming to X's 275-char ceiling
    trimmed = video_watcher.append_cta_and_fit(
        meta["caption"],
        meta["hashtags"],
        meta["cta"],
        platform="x",
        max_chars=275,
    )
    assert len(trimmed) <= 275
    assert trimmed.endswith(settings.DEFAULT_CTA)


def test_sidecar_txt_and_llm_fallback(tmp_path: Path):
    mp4_txt = tmp_path / "review_clip.mp4"
    mp4_txt.write_bytes(b"mp4")
    (tmp_path / "review_clip.txt").write_text(
        "Quick Product Review\nSaves 2 hours every day. #tools #review",
        encoding="utf-8",
    )
    cfg = _make_cfg(tmp_path)
    meta_txt = video_watcher.resolve_video_metadata(mp4_txt, cfg=cfg)
    assert meta_txt["title"] == "Quick Product Review"
    assert "#tools" in meta_txt["hashtags"]
    assert settings.DEFAULT_CTA in meta_txt["full_caption"]

    # No sidecar -> LLM fallback -> deterministic fallback when no API key is set
    mp4_bare = tmp_path / "best_ai_gadget_2026.mp4"
    mp4_bare.write_bytes(b"mp4")
    with patch.dict("os.environ", {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False), patch(
        "scripts.llm._read_env_fallback", return_value={}
    ):
        meta_bare = video_watcher.resolve_video_metadata(mp4_bare, cfg=cfg)
    assert meta_bare["source"] == "deterministic_fallback"
    assert "Best Ai Gadget 2026" in meta_bare["title"]
    assert settings.DEFAULT_CTA in meta_bare["full_caption"]


def test_scan_local_videos_dedup_and_ignores_temp(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True)
    state_file = tmp_path / "state.json"

    (incoming / "alpha.mp4").write_bytes(b"video-bytes")
    (incoming / "partial.mp4.part").write_bytes(b"partial")
    (incoming / "empty.mp4").write_bytes(b"")
    (incoming / "notes.txt").write_text("not a video", encoding="utf-8")

    first = video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    assert len(first) == 1
    assert first[0]["filename"] == "alpha.mp4"

    # Re-scan must not enqueue duplicates
    second = video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    assert second == []


def test_retry_only_failed_platforms_max_3_then_skip_and_archive(tmp_path: Path):
    cfg = _make_cfg(tmp_path, post_action="archive")
    for p in ("instagram", "youtube_studio", "facebook"):
        cfg["platforms"][p]["enabled"] = False
    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True)
    state_file = tmp_path / "state.json"

    mp4 = incoming / "promo.mp4"
    mp4.write_bytes(b"promo-video")
    (incoming / "promo.txt").write_text("Promo Headline\nCheck this out #promo", encoding="utf-8")

    video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    st = ledger.load_state(state_file)
    entry = st["videos"][0]

    adapters = [_DummyAdapter("x", 275), _DummyAdapter("threads", 480), _DummyAdapter("dailymotion", 2900)]
    calls: dict[str, int] = {"x": 0, "threads": 0, "dailymotion": 0}

    def fake_worker(adapter, payload, timeout):
        p = adapter.platform_name
        calls[p] += 1
        if p == "x":
            return PublishResult(platform="x", success=True, verified=True, url="https://x.com/u/status/1")
        if p == "threads":
            # Fail once, succeed on retry 2
            if calls[p] == 1:
                return PublishResult(platform="threads", success=False, error="transient timeout")
            return PublishResult(platform="threads", success=True, verified=True, url="https://threads.net/@u/post/2")
        # Always fail on dailymotion -> max 3 retries then skipped
        return PublishResult(platform="dailymotion", success=False, error="upload error")

    with patch("scripts.settings.get_active_adapters", return_value=adapters), patch(
        "scripts.video_watcher._dispatch_worker", side_effect=fake_worker
    ), patch("scripts.notify.notify_publish") as mock_notify:
        res = video_watcher.process_video(
            entry,
            slot_label="10:00",
            cfg=cfg,
            state_path=state_file,
            retry_delay_seconds=0,
        )

    assert calls == {"x": 1, "threads": 2, "dailymotion": 3}
    assert res["status"] == "completed_with_skips"
    assert res["platforms"]["x"]["status"] == ledger.STATUS_PUBLISHED_VERIFIED
    assert res["platforms"]["threads"]["status"] == ledger.STATUS_PUBLISHED_VERIFIED
    assert res["platforms"]["dailymotion"]["status"] == ledger.STATUS_SKIPPED
    assert res["platforms"]["dailymotion"]["retries"] == 3

    # Telegram / notification summary was dispatched once
    mock_notify.assert_called_once()
    notify_results = mock_notify.call_args.kwargs["results"]
    assert notify_results["x"]["success"] is True
    assert notify_results["dailymotion"]["status"] == "skipped"

    # Video + sidecar archived
    assert not mp4.exists()
    assert (Path(cfg["watcher"]["archive_dir"]) / "promo.mp4").exists()
    assert (Path(cfg["watcher"]["archive_dir"]) / "promo.txt").exists()


def test_delete_post_action_removes_video_after_completion(tmp_path: Path):
    cfg = _make_cfg(tmp_path, post_action="delete")
    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True)
    state_file = tmp_path / "state.json"

    mp4 = incoming / "delete_me.mp4"
    mp4.write_bytes(b"video-bytes")
    video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    entry = ledger.load_state(state_file)["videos"][0]

    adapters = [_DummyAdapter("x", 275)]
    with patch("scripts.settings.get_active_adapters", return_value=adapters), patch(
        "scripts.video_watcher._dispatch_worker",
        return_value=PublishResult(platform="x", success=True, verified=True, url="https://x.com/u/status/9"),
    ), patch("scripts.notify.notify_publish"):
        res = video_watcher.process_video(
            entry,
            slot_label="15:00",
            cfg=cfg,
            state_path=state_file,
            retry_delay_seconds=0,
        )

    assert res["post_action"] == "deleted"
    assert not mp4.exists()


def test_sync_google_drive_downloads_new_mp4_and_skips_seen(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    cfg["watcher"]["google_drive"]["enabled"] = True
    cfg["watcher"]["google_drive"]["folder_id"] = "folder123"
    cfg["watcher"]["google_drive"]["download_dir"] = cfg["watcher"]["local_dir"]
    state_file = tmp_path / "state.json"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {
        "files": [
            {"id": "drv_1", "name": "reel1.mp4"},
            {"id": "drv_1_txt", "name": "reel1.txt"},
        ]
    }

    def fake_download(_svc, file_id, dest_path: Path):
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.suffix == ".mp4":
            dest_path.write_bytes(b"drive-mp4")
        else:
            dest_path.write_text("Drive Video\nGreat hook #affiliate", encoding="utf-8")
        return dest_path

    with patch("scripts.video_watcher._build_gdrive_service", return_value=mock_service), patch(
        "scripts.video_watcher._download_drive_file", side_effect=fake_download
    ):
        enqueued = video_watcher.scan_all(cfg=cfg, state_path=state_file)
        assert len(enqueued) == 1
        assert enqueued[0]["source"] == "gdrive"
        assert enqueued[0]["drive_file_id"] == "drv_1"

        # Second scan skips drv_1 because it is already in state.json
        second = video_watcher.scan_all(cfg=cfg, state_path=state_file)
        assert second == []


def test_sync_google_drive_avoids_filename_collision(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    cfg["watcher"]["google_drive"]["enabled"] = True
    cfg["watcher"]["google_drive"]["folder_id"] = "folder123"
    cfg["watcher"]["google_drive"]["download_dir"] = cfg["watcher"]["local_dir"]
    state_file = tmp_path / "state.json"

    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True, exist_ok=True)
    # Pre-existing local file with same name from earlier batch
    (incoming / "clip.mp4").write_bytes(b"existing-batch")

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {
        "files": [{"id": "drv999888", "name": "clip.mp4"}]
    }

    def fake_download(_svc, _fid, dest_path: Path):
        dest_path.write_bytes(b"new-drive-batch")
        return dest_path

    with patch("scripts.video_watcher._build_gdrive_service", return_value=mock_service), patch(
        "scripts.video_watcher._download_drive_file", side_effect=fake_download
    ):
        downloaded = video_watcher.sync_google_drive(cfg=cfg, state_path=state_file)

    assert "drv999_clip.mp4" in downloaded
    assert (incoming / "clip.mp4").read_bytes() == b"existing-batch"
    assert (incoming / "drv999_clip.mp4").read_bytes() == b"new-drive-batch"


def test_doctor_detects_docker_directory_bind_mount_mistake(tmp_path: Path):
    from scripts import doctor

    bad_state_dir = tmp_path / "state.json"
    bad_state_dir.mkdir()
    fake_cfg = {
        "state_path": str(bad_state_dir),
        "watcher": {"local_dir": str(tmp_path / "in"), "archive_dir": str(tmp_path / "arch")},
    }
    with patch("scripts.doctor.settings.load", return_value=fake_cfg), patch.object(doctor, "ROOT", tmp_path):
        status, msg = doctor.check_dirs()
    assert status == doctor.BAD
    assert "directory" in msg


def test_cleanup_completed_video_defers_when_platform_non_terminal(tmp_path: Path):
    cfg = _make_cfg(tmp_path, post_action="archive")
    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True)
    mp4 = incoming / "pending_retry.mp4"
    mp4.write_bytes(b"video-bytes")
    state_file = tmp_path / "state.json"

    entry = {
        "video_id": "v_pend",
        "local_path": str(mp4),
        "platforms": {
            "x": {"status": ledger.STATUS_PUBLISHED_VERIFIED},
            "threads": {"status": ledger.STATUS_FAILED, "retries": 1},
            "dailymotion": {"status": ledger.STATUS_PUBLISHED_VERIFIED},
        },
    }
    res = video_watcher.cleanup_completed_video(entry, cfg=cfg, state_path=state_file)
    assert res == "deferred:pending_retry"
    assert mp4.exists()


def test_process_video_fails_fast_on_auth_error_without_burning_retries(tmp_path: Path):
    cfg = _make_cfg(tmp_path, post_action="archive")
    incoming = Path(cfg["watcher"]["local_dir"])
    incoming.mkdir(parents=True)
    state_file = tmp_path / "state.json"

    mp4 = incoming / "auth_fail.mp4"
    mp4.write_bytes(b"video-bytes")
    video_watcher.scan_local_videos(cfg=cfg, state_path=state_file)
    entry = ledger.load_state(state_file)["videos"][0]

    adapters = [_DummyAdapter("x", 280)]
    with patch("scripts.settings.get_active_adapters", return_value=adapters), patch(
        "scripts.video_watcher._dispatch_worker",
        return_value=PublishResult(platform="x", success=False, error="Not logged in to X"),
    ) as mock_worker, patch("scripts.notify.notify_publish"):
        res = video_watcher.process_video(
            entry,
            slot_label="10:00",
            cfg=cfg,
            state_path=state_file,
            retry_delay_seconds=0,
        )

    assert mock_worker.call_count == 1
    assert res["platforms"]["x"]["retries"] == 1
    assert res["post_action"] == "deferred:pending_retry"
    assert mp4.exists()


def test_sync_google_drive_paginates_next_page_token(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    cfg["watcher"]["google_drive"]["enabled"] = True
    cfg["watcher"]["google_drive"]["folder_id"] = "folder123"
    cfg["watcher"]["google_drive"]["download_dir"] = cfg["watcher"]["local_dir"]
    state_file = tmp_path / "state.json"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.side_effect = [
        {"files": [{"id": "drv_p1", "name": "p1.mp4"}], "nextPageToken": "tok2"},
        {"files": [{"id": "drv_p2", "name": "p2.mp4"}]},
    ]

    def fake_download(_svc, _fid, dest_path: Path):
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"mp4")
        return dest_path

    with patch("scripts.video_watcher._build_gdrive_service", return_value=mock_service), patch(
        "scripts.video_watcher._download_drive_file", side_effect=fake_download
    ):
        downloaded = video_watcher.sync_google_drive(cfg=cfg, state_path=state_file)

    assert downloaded == {"p1.mp4": "drv_p1", "p2.mp4": "drv_p2"}


def test_notify_send_notification_escapes_single_quotes_on_win32():
    from scripts import notify

    with patch.object(notify.sys, "platform", "win32"), patch("scripts.notify.subprocess.run") as mock_run:
        notify.send_notification("It's live", "Video 'clip.mp4' failed")

    cmd_args = mock_run.call_args.args[0]
    ps_script = cmd_args[-1]
    assert "It''s live" in ps_script
    assert "Video ''clip.mp4'' failed" in ps_script
