"""Tests for upgraded X and Threads adapters supporting .mp4 uploads."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from adapters.base import MediaContractError, PublishPayload
from adapters.threads import ThreadsAdapter
from adapters.x import XAdapter
from scripts import settings, validator


def test_validator_video_mode_allows_client_cta_and_hashtags():
    cta = settings.DEFAULT_CTA
    text = f"Check out this workflow breakdown! #affiliatemarketing #tools\n\n{cta}"
    ok, errs = validator.validate_draft_guardrails(
        draft={"text": text, "kind": "video"},
        platform="x",
        raise_on_error=True,
        video_mode=True,
    )
    assert ok is True
    assert errs == []


def test_x_adapter_publishes_mp4_via_post_do_post(tmp_path: Path):
    mp4 = tmp_path / "demo.mp4"
    mp4.write_bytes(b"fake-mp4")

    adapter = XAdapter()
    assert adapter.capabilities.supports_video is True

    payload = PublishPayload(
        text=f"Watch this quick demo #demo\n\n{settings.DEFAULT_CTA}",
        media_paths=[mp4],
        media_type="video",
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.post.do_post",
        new=AsyncMock(return_value={"posted": True, "verified": True, "tweet_url": "https://x.com/u/status/42", "toast_sent": True}),
    ) as mock_do_post:
        res = adapter.publish(payload)

    assert res.success is True
    assert res.verified is True
    assert res.url == "https://x.com/u/status/42"
    call_kwargs = mock_do_post.call_args.kwargs
    assert call_kwargs["video"] == mp4
    assert call_kwargs["kind"] == "video"


def test_x_adapter_fails_closed_when_video_missing(tmp_path: Path):
    adapter = XAdapter()
    payload = PublishPayload(
        text="Missing video",
        media_paths=[tmp_path / "does_not_exist.mp4"],
        media_type="video",
    )
    with patch("scripts.browser.ensure_chrome", return_value=True):
        with pytest.raises(MediaContractError):
            adapter.publish(payload)


def test_threads_adapter_attaches_and_publishes_mp4(tmp_path: Path):
    mp4 = tmp_path / "reel.mp4"
    mp4.write_bytes(b"fake-mp4")

    adapter = ThreadsAdapter(handle="creator")
    assert adapter.capabilities.supports_video is True

    fake_page = MagicMock()
    fake_page.__aexit__ = AsyncMock(return_value=None)

    async def fake_send(method, **params):
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 7}
        return {}

    fake_page.send = AsyncMock(side_effect=fake_send)

    eval_responses = {
        "HYDRATED": json.dumps({"loading": False, "button": True}),
        "TRIGGER": "clicked",
        "FOCUS": json.dumps({"status": "focused", "coords": {"x": 100, "y": 100}}),
        "PREVIEW": "1",
        "POST_READY": True,
        "SUBMIT": json.dumps({"clicked": True}),
        "CONFIRMED": json.dumps({"editor_open": False, "posting": False, "posted": True}),
        "PERMALINK": "https://www.threads.net/@creator/post/XYZ123",
    }

    async def fake_eval(expr: str):
        if "Loading" in expr:
            return eval_responses["HYDRATED"]
        if "already_open" in expr:
            return eval_responses["TRIGGER"]
        if "is_active" in expr:
            return eval_responses["FOCUS"]
        if "blob:" in expr:
            return eval_responses["PREVIEW"]
        if "aria-disabled" in expr:
            return eval_responses["POST_READY"]
        if "composer_not_laid_out" in expr:
            return eval_responses["SUBMIT"]
        if "editor_open" in expr:
            return eval_responses["CONFIRMED"]
        if "toastScopes" in expr:
            return eval_responses["PERMALINK"]
        return None

    fake_page.eval = AsyncMock(side_effect=fake_eval)

    payload = PublishPayload(
        text=f"Reel caption\n\n{settings.DEFAULT_CTA}",
        media_paths=[mp4],
        media_type="video",
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch.object(adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)):
        res = adapter.publish(payload)

    assert res.success is True
    assert res.verified is True
    assert res.post_id == "XYZ123"
    assert res.url == "https://www.threads.net/@creator/post/XYZ123"
    assert res.raw_response["is_video"] is True
