"""Tests for config schema, crash-safe ledger, and 3x/day jittered scheduler."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from scripts import due, ledger, settings


def test_config_example_schema_matches_requirements():
    example = json.loads(Path("config.example.json").read_text(encoding="utf-8"))
    assert example["slots"] == ["10:00", "15:00", "20:00"]
    assert example["enable_text_rotation"] is False
    assert example["caption"]["cta"] == "for bonus content check link in bio. drop a comment and follow me"
    assert example["publish"]["max_retries"] == 3

    platforms = example["platforms"]
    for req_plat in ("x", "threads", "instagram", "youtube_studio", "facebook", "dailymotion"):
        assert req_plat in platforms
        assert platforms[req_plat]["enabled"] is True
    assert platforms["bluesky"]["enabled"] is False
    assert platforms["linkedin"]["enabled"] is False


def test_ledger_crash_recovery_from_backup_and_journal(tmp_path: Path):
    state_file = tmp_path / "state.json"
    ledger.enqueue_video(
        {
            "video_id": "vid1",
            "filename": "vid1.mp4",
            "local_path": str(tmp_path / "vid1.mp4"),
            "size_bytes": 100,
        },
        target_platforms=["x", "threads"],
        path=state_file,
    )

    # Corrupt primary state.json -> load_state restores from .bak and quarantines corrupt file
    state_file.write_text("{corrupt json", encoding="utf-8")
    restored = ledger.load_state(state_file)
    assert len(restored["videos"]) == 1
    assert restored["videos"][0]["video_id"] == "vid1"
    assert list(tmp_path.glob("state.json.corrupt.*"))


def test_due_3x_day_jitter_and_gap(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(due, "PLANS", tmp_path / "drafts")
    cfg = json.loads(json.dumps(settings.DEFAULTS))
    plan = due.make_plan("2026-11-28", cfg=cfg)
    assert len(plan["slots"]) == 3

    times = [datetime.fromisoformat(s["due_at"]) for s in plan["slots"]]
    assert times[1] - times[0] >= (times[1] - times[1])  # monotonic order
    assert (times[1] - times[0]).total_seconds() >= 3 * 3600
    assert (times[2] - times[1]).total_seconds() >= 3 * 3600
