"""Tests for Instagram Reels, YouTube Studio Shorts, and Facebook Reels CDP adapters."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from adapters.base import MediaContractError, PublishPayload
from adapters.facebook import FacebookAdapter
from adapters.instagram import InstagramAdapter
from adapters.youtube_studio import YouTubeStudioAdapter


def _make_fake_page(eval_fn):
    page = MagicMock()
    page.__aexit__ = AsyncMock(return_value=None)

    async def fake_send(method, **params):
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 10}
        return {}

    page.send = AsyncMock(side_effect=fake_send)
    page.eval = AsyncMock(side_effect=eval_fn)
    page.goto = AsyncMock(return_value=None)
    return page


def test_instagram_adapter_publishes_reel_mp4(tmp_path: Path):
    mp4 = tmp_path / "ig_reel.mp4"
    mp4.write_bytes(b"mp4-data")

    adapter = InstagramAdapter(handle="creator_ig")
    assert adapter.capabilities.supports_video is True

    async def fake_eval(expr: str):
        if "New post" in expr and "clicked_create" in expr:
            return json.dumps({"status": "clicked_create", "coords": {"x": 50, "y": 50}})
        if "clicked_post" in expr:
            return "clicked_post"
        if "Video posts" in expr or "okBtn" in expr:
            return False
        if "video[src^=" in expr:
            return "1"
        if "=== 'next'" in expr:
            return json.dumps({"status": "clicked", "coords": {"x": 100, "y": 100}})
        if "Write a caption" in expr:
            return json.dumps({"status": "focused", "coords": {"x": 200, "y": 200}})
        if "=== 'share'" in expr:
            return json.dumps({"status": "clicked", "coords": {"x": 300, "y": 100}})
        if "your reel has been shared" in expr:
            return json.dumps({"dialog_open": False, "shared": True, "sharing": False, "error": False})
        if "/reel/" in expr:
            return json.dumps([{"href": "https://www.instagram.com/reel/C999abc/", "text": "Reel"}])
        return json.dumps({"logged_in": True, "handle": "creator_ig"})

    fake_page = _make_fake_page(fake_eval)
    payload = PublishPayload(
        text="IG caption\n\nfor bonus content check link in bio. drop a comment and follow me",
        media_paths=[mp4],
        media_type="video",
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)), patch(
        "scripts.browser.human_type", new=AsyncMock(return_value=None)
    ), patch.object(adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)):
        res = adapter.publish(payload)

    assert res.success is True
    assert res.verified is True
    assert res.post_id == "C999abc"
    assert res.url == "https://www.instagram.com/reel/C999abc/"


def test_youtube_studio_adapter_publishes_short_mp4(tmp_path: Path):
    mp4 = tmp_path / "short.mp4"
    mp4.write_bytes(b"mp4-data")

    adapter = YouTubeStudioAdapter()
    assert adapter.capabilities.supports_video is True

    async def fake_eval(expr: str):
        if "picker_open" in expr:
            return json.dumps({"status": "clicked_create", "coords": {"x": 80, "y": 40}})
        if "clicked_upload" in expr:
            return "clicked_upload"
        if "box_count" in expr:
            return json.dumps({"ready": True, "box_count": 2, "video_url": "https://youtu.be/AbCdEf12345"})
        if "VIDEO_MADE_FOR_KIDS" in expr:
            return json.dumps({"ok": True, "kids_selected": True, "video_url": "https://youtu.be/AbCdEf12345"})
        if "#next-button" in expr:
            return "clicked"
        if "still_uploading" in expr:
            return json.dumps({"clicked_done": True, "video_url": "https://youtu.be/AbCdEf12345"})
        if "ytcp-video-share-dialog" in expr:
            return json.dumps({"done": True, "video_url": "https://youtu.be/AbCdEf12345"})
        return json.dumps({"logged_in": True, "channel": "MyAffiliateChannel"})

    fake_page = _make_fake_page(fake_eval)
    payload = PublishPayload(
        text="YT Shorts desc\n\nfor bonus content check link in bio. drop a comment and follow me",
        media_paths=[mp4],
        media_type="video",
        extra_metadata={"title": "Best AI Tool 2026"},
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)), patch.object(
        adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)
    ):
        res = adapter.publish(payload)

    assert res.success is True
    assert res.verified is True
    assert res.post_id == "AbCdEf12345"
    assert res.url == "https://youtu.be/AbCdEf12345"


def test_facebook_adapter_page_and_profile_fallback(tmp_path: Path):
    mp4 = tmp_path / "fb_reel.mp4"
    mp4.write_bytes(b"mp4-data")

    adapter_page = FacebookAdapter(page_name="Affiliate Deals Page")
    adapter_profile = FacebookAdapter(page_name="")

    async def fake_eval(expr: str):
        if "targetPage" in expr:
            return json.dumps({"status": "already_active"})
        if "video[src^=" in expr:
            return "1"
        if "Describe your reel" in expr:
            return json.dumps({"status": "focused", "coords": {"x": 150, "y": 250}})
        if "txt === 'publish'" in expr:
            return json.dumps({"status": "clicked", "label": "Publish", "coords": {"x": 200, "y": 400}})
        if "your reel has been published" in expr:
            return json.dumps({"published": True, "error": False, "url": "https://www.facebook.com/reel/777888"})
        return json.dumps({"logged_in": True})

    fake_page = _make_fake_page(fake_eval)
    payload = PublishPayload(
        text="FB Reel caption\n\nfor bonus content check link in bio. drop a comment and follow me",
        media_paths=[mp4],
        media_type="video",
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)), patch(
        "scripts.browser.human_type", new=AsyncMock(return_value=None)
    ), patch.object(adapter_page, "_open_stealth", new=AsyncMock(return_value=fake_page)), patch.object(
        adapter_profile, "_open_stealth", new=AsyncMock(return_value=fake_page)
    ):
        res_page = adapter_page.publish(payload)
        res_prof = adapter_profile.publish(payload)

    assert res_page.success is True
    assert res_page.raw_response["target_mode"] == "page"
    assert res_page.url == "https://www.facebook.com/reel/777888"
    assert res_prof.success is True
    assert res_prof.raw_response["target_mode"] == "profile"


def test_cdp_adapters_fail_closed_on_missing_video(tmp_path: Path):
    missing = PublishPayload(text="Missing", media_paths=[tmp_path / "nope.mp4"], media_type="video")
    for cls in (InstagramAdapter, YouTubeStudioAdapter, FacebookAdapter):
        with pytest.raises(MediaContractError):
            cls().publish(missing)


def test_facebook_page_switch_opens_menu_when_not_visible(tmp_path: Path):
    mp4 = tmp_path / "reel_sw.mp4"
    mp4.write_bytes(b"fake-mp4")
    adapter_page = FacebookAdapter(port=9444, page_name="My Brand Page")
    switch_calls = []

    async def fake_eval(expr: str):
        if "targetPage" in expr:
            switch_calls.append(expr)
            if len(switch_calls) == 1:
                return json.dumps({"status": "opened_menu"})
            return json.dumps({"status": "switched"})
        if "video[src^=" in expr:
            return "1"
        if "Describe your reel" in expr:
            return json.dumps({"status": "focused", "coords": {"x": 100, "y": 200}})
        if "txt === 'publish'" in expr:
            return json.dumps({"status": "clicked", "label": "Publish", "coords": {"x": 200, "y": 400}})
        if "your reel has been published" in expr:
            return json.dumps({"published": True, "error": False, "url": "https://www.facebook.com/reel/999"})
        return json.dumps({"logged_in": True})

    fake_page = _make_fake_page(fake_eval)
    payload = PublishPayload(text="FB Page switch test", media_paths=[mp4], media_type="video")

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)), patch(
        "scripts.browser.human_type", new=AsyncMock(return_value=None)
    ), patch.object(adapter_page, "_open_stealth", new=AsyncMock(return_value=fake_page)):
        res = adapter_page.publish(payload)

    assert res.success is True
    assert len(switch_calls) == 2


def test_youtube_studio_uses_cdp_insert_text_fallback_when_lengths_zero(tmp_path: Path):
    mp4 = tmp_path / "short_fb.mp4"
    mp4.write_bytes(b"fake-mp4")
    adapter = YouTubeStudioAdapter(port=9444)

    async def fake_eval(expr: str):
        if "picker_open" in expr:
            return json.dumps({"status": "clicked_create", "coords": {"x": 10, "y": 10}})
        if "clicked_upload" in expr:
            return "clicked_upload"
        if "box_count" in expr:
            return json.dumps({"ready": True, "box_count": 2, "video_url": "https://youtu.be/fb12345"})
        if "VIDEO_MADE_FOR_KIDS" in expr:
            return json.dumps({"ok": True, "title_len": 0, "desc_len": 0, "kids_selected": True})
        if "#next-button" in expr:
            return "clicked"
        if "still_uploading" in expr:
            return json.dumps({"clicked_done": True, "video_url": "https://youtu.be/fb12345"})
        if "ytcp-video-share-dialog" in expr:
            return json.dumps({"done": True, "video_url": "https://youtu.be/fb12345"})
        return json.dumps({"logged_in": True})

    fake_page = _make_fake_page(fake_eval)
    payload = PublishPayload(
        text="Fallback desc",
        media_paths=[mp4],
        media_type="video",
        extra_metadata={"title": "Fallback Title"},
    )

    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)), patch.object(
        adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)
    ):
        res = adapter.publish(payload)

    assert res.success is True
    insert_calls = [c for c in fake_page.send.await_args_list if c.args and c.args[0] == "Input.insertText"]
    assert len(insert_calls) == 2


def test_instagram_check_session_rejects_popular_logged_out_link():
    from adapters.instagram import CHECK_SESSION_JS

    assert "'popular'" in CHECK_SESSION_JS
    assert 'a[href*="/accounts/login"]' in CHECK_SESSION_JS

    adapter = InstagramAdapter(port=9444)

    async def fake_eval(_expr: str):
        return json.dumps({"logged_in": False, "handle": None, "url": "https://www.instagram.com/"})

    fake_page = _make_fake_page(fake_eval)
    with patch("scripts.browser.ensure_chrome", return_value=True), patch(
        "scripts.browser.settle_page", new=AsyncMock(return_value=None)
    ), patch("asyncio.sleep", new=AsyncMock(return_value=None)), patch.object(
        adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)
    ):
        res = adapter.check_session()

    assert res["ok"] is False
    assert res["handle"] is None
