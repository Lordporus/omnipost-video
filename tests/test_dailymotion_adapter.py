"""Tests for Dailymotion Official Free API adapter."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from adapters.base import MediaContractError, PublishPayload
from adapters.dailymotion import DailymotionAdapter


def _mock_resp(status_code: int, payload: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


def test_dailymotion_check_session_and_publish_mp4(tmp_path: Path):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"fake-video-stream")

    env = {
        "DAILYMOTION_API_KEY": "key123",
        "DAILYMOTION_API_SECRET": "sec123",
        "DAILYMOTION_USERNAME": "aff_creator",
        "DAILYMOTION_PASSWORD": "pw",
    }

    def fake_post(url, data=None, files=None, headers=None, timeout=None):
        if url.endswith("/oauth/token"):
            return _mock_resp(200, {"access_token": "tok_abc"})
        if "upload.dailymotion" in url:
            return _mock_resp(200, {"url": "https://upload.dailymotion.com/file/999"})
        if url.endswith("/me/videos"):
            assert data["title"] == "Top 3 Affiliate Picks"
            assert data["tags"] == "affiliate,deals"
            assert data["is_created_for_kids"] == "false"
            return _mock_resp(200, {"id": "x8abc12"})
        raise AssertionError(f"Unexpected POST {url}")

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.endswith("/me"):
            return _mock_resp(200, {"id": "u1", "username": "aff_creator"})
        if url.endswith("/file/upload"):
            return _mock_resp(200, {"upload_url": "https://upload.dailymotion.com/upload/1"})
        if "/video/x8abc12" in url:
            return _mock_resp(200, {"id": "x8abc12", "status": "published"})
        raise AssertionError(f"Unexpected GET {url}")

    with patch.dict("os.environ", env, clear=False), patch(
        "adapters.dailymotion.requests.post", side_effect=fake_post
    ), patch("adapters.dailymotion.requests.get", side_effect=fake_get):
        adapter = DailymotionAdapter()
        sess = adapter.check_session()
        assert sess["ok"] is True
        assert sess["handle"] == "aff_creator"

        payload = PublishPayload(
            text="Check this tool\n\nfor bonus content check link in bio. drop a comment and follow me",
            media_paths=[mp4],
            media_type="video",
            extra_metadata={"title": "Top 3 Affiliate Picks", "hashtags": ["#affiliate", "#deals"]},
        )
        res = adapter.publish(payload)
        assert res.success is True
        assert res.verified is True
        assert res.post_id == "x8abc12"
        assert res.url == "https://www.dailymotion.com/video/x8abc12"
        assert adapter.verify("x8abc12", "Check this") is True


def test_dailymotion_fails_closed_when_video_missing(tmp_path: Path):
    adapter = DailymotionAdapter()
    payload = PublishPayload(
        text="Missing",
        media_paths=[tmp_path / "missing.mp4"],
        media_type="video",
    )
    with pytest.raises(MediaContractError):
        adapter.publish(payload)


def test_dailymotion_cdp_mode_check_session_and_publish(tmp_path: Path):
    mp4 = tmp_path / "dm_cdp.mp4"
    mp4.write_bytes(b"fake-dm-mp4")

    async def fake_eval(expr: str):
        if "OPEN_UPLOAD_MENU_JS" in expr or "file_input_ready" in expr:
            return "file_input_ready"
        if "__TITLE_TEXT__" in expr or "setNative" in expr:
            return json.dumps({"ready": True, "has_desc": True})
        if "CLICK_PUBLISH_JS" in expr or "save changes" in expr:
            return json.dumps({"status": "clicked", "coords": {"x": 120, "y": 240}})
        if "ready to watch" in expr:
            return json.dumps({"done": True, "url": "https://www.dailymotion.com/partner/x6r60hy/media/video/details/xc0zhei"})
        return json.dumps({"logged_in": True, "handle": "Buildwithporus"})

    import json
    fake_page = MagicMock()
    fake_page.eval = AsyncMock(side_effect=fake_eval)

    async def fake_send(method: str, **_kwargs):
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 99}
        return {}

    fake_page.send = AsyncMock(side_effect=fake_send)
    fake_page.__aexit__ = AsyncMock(return_value=None)

    adapter = DailymotionAdapter()
    payload = PublishPayload(
        text="DM CDP caption",
        media_paths=[mp4],
        media_type="video",
        extra_metadata={"title": "DM CDP Title"},
    )

    with patch.object(adapter, "_has_api_credentials", return_value=False), patch(
        "scripts.browser.ensure_chrome", return_value=True
    ), patch("scripts.browser.settle_page", new=AsyncMock(return_value=None)), patch(
        "scripts.browser.human_move_and_click", new=AsyncMock(return_value=None)
    ), patch("asyncio.sleep", new=AsyncMock(return_value=None)), patch.object(
        adapter, "_open_stealth", new=AsyncMock(return_value=fake_page)
    ):
        sess = adapter.check_session()
        assert sess["ok"] is True
        assert sess["mode"] == "cdp"
        assert sess["handle"] == "Buildwithporus"

        res = adapter.publish(payload)
        assert res.success is True
        assert res.verified is True
        assert res.post_id == "xc0zhei"
        assert res.url == "https://www.dailymotion.com/partner/x6r60hy/media/video/details/xc0zhei"
