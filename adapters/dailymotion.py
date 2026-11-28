"""Dailymotion Official Free Data API adapter for OmniPost Video.

Uses Dailymotion's free OAuth password grant + multipart upload flow with zero
monthly API fees and zero browser overhead.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

from adapters.base import (
    VIDEO_EXTENSIONS,
    AdapterError,
    MediaContractError,
    PlatformAdapter,
    PlatformCapabilities,
    PublishPayload,
    PublishResult,
)
from scripts import settings

DAILYMOTION_API_BASE = "https://api.dailymotion.com"
DEFAULT_TIMEOUT = 30.0
UPLOAD_TIMEOUT = 300.0


def _read_env_fallback() -> dict[str, str]:
    env_path = settings.ROOT / ".env"
    if not env_path.exists() or not env_path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip("\"'")
    except Exception:
        pass
    return out


def _get_cred(key: str, env_fallback: dict[str, str]) -> str:
    val = os.environ.get(key)
    if val is not None and val.strip():
        return val.strip()
    return str(env_fallback.get(key, "")).strip()


class DailymotionAdapter(PlatformAdapter):
    """Adapter for Dailymotion using the official free REST API."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT):
        self._timeout = timeout
        cfg = settings.load()
        self._cfg = (cfg.get("platforms") or {}).get("dailymotion") or {}

    @property
    def platform_name(self) -> str:
        return "dailymotion"

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            max_characters=3000,
            supports_markdown=False,
            supports_images=False,
            max_images=0,
            supports_video=True,
            max_video_size_mb=2048,
            supported_video_extensions=(".mp4", ".mov", ".m4v", ".webm"),
            supports_pdf_carousel=False,
            requires_public_image_url=False,
        )

    def _load_credentials(self) -> dict[str, str]:
        fallback = _read_env_fallback()
        return {
            "api_key": _get_cred("DAILYMOTION_API_KEY", fallback),
            "api_secret": _get_cred("DAILYMOTION_API_SECRET", fallback),
            "username": _get_cred("DAILYMOTION_USERNAME", fallback),
            "password": _get_cred("DAILYMOTION_PASSWORD", fallback),
        }

    def _get_access_token(self) -> str:
        creds = self._load_credentials()
        missing = [k for k, v in creds.items() if not v]
        if missing:
            raise AdapterError(
                f"Dailymotion credentials missing in .env/environment: {', '.join(missing)}",
                platform="dailymotion",
                stage="auth",
                context={"missing": missing},
            )

        resp = requests.post(
            f"{DAILYMOTION_API_BASE}/oauth/token",
            data={
                "grant_type": "password",
                "client_id": creds["api_key"],
                "client_secret": creds["api_secret"],
                "username": creds["username"],
                "password": creds["password"],
                "scope": "manage_videos",
            },
            timeout=self._timeout,
        )
        if resp.status_code >= 400:
            raise AdapterError(
                f"Dailymotion OAuth token error ({resp.status_code}): {resp.text[:250]}",
                platform="dailymotion",
                stage="auth",
            )
        token = resp.json().get("access_token")
        if not token:
            raise AdapterError(
                "Dailymotion OAuth response missing access_token",
                platform="dailymotion",
                stage="auth",
            )
        return str(token)

    def check_session(self) -> dict[str, Any]:
        """Verify Dailymotion API credentials and active channel handle."""
        try:
            token = self._get_access_token()
            resp = requests.get(
                f"{DAILYMOTION_API_BASE}/me",
                params={"fields": "id,username,screenname"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "platform": "dailymotion",
                    "handle": None,
                    "error": f"Dailymotion /me failed ({resp.status_code}): {resp.text[:200]}",
                }
            data = resp.json()
            handle = data.get("username") or data.get("screenname") or data.get("id")
            return {
                "ok": bool(handle),
                "platform": "dailymotion",
                "handle": handle,
                "error": None if handle else "Dailymotion user profile empty",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "dailymotion",
                "handle": None,
                "error": str(exc),
            }

    def publish(self, payload: PublishPayload) -> PublishResult:
        """Upload and publish an .mp4 video via Dailymotion's official API."""
        video_candidates = payload.video_paths()
        if not video_candidates:
            raise MediaContractError(
                "Dailymotion payload has no video file path",
                platform="dailymotion",
                stage="media_contract",
            )
        video_path = Path(video_candidates[0])
        if not video_path.exists():
            raise MediaContractError(
                f"Dailymotion video file does not exist: {video_path}",
                platform="dailymotion",
                stage="media_contract",
            )
        if video_path.suffix.lower() not in VIDEO_EXTENSIONS:
            raise MediaContractError(
                f"Unsupported Dailymotion video format: {video_path.suffix}",
                platform="dailymotion",
                stage="media_contract",
            )

        try:
            token = self._get_access_token()
            headers = {"Authorization": f"Bearer {token}"}

            # 1. Request upload URL
            up_req = requests.get(
                f"{DAILYMOTION_API_BASE}/file/upload",
                headers=headers,
                timeout=self._timeout,
            )
            if up_req.status_code >= 400:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"Dailymotion upload URL request failed ({up_req.status_code}): {up_req.text[:200]}",
                )
            upload_url = up_req.json().get("upload_url")
            if not upload_url:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error="Dailymotion /file/upload response missing upload_url",
                )

            # 2. Stream multipart .mp4 upload
            with open(video_path, "rb") as fh:
                up_resp = requests.post(
                    upload_url,
                    files={"file": (video_path.name, fh, "video/mp4")},
                    timeout=UPLOAD_TIMEOUT,
                )
            if up_resp.status_code >= 400:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"Dailymotion file upload failed ({up_resp.status_code}): {up_resp.text[:200]}",
                )
            uploaded_file_url = up_resp.json().get("url")
            if not uploaded_file_url:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error="Dailymotion upload response missing file url",
                )

            # 3. Create video record
            meta = payload.extra_metadata or {}
            title = str(meta.get("title") or video_path.stem).strip()[:255]
            raw_tags = meta.get("hashtags") or []
            clean_tags = ",".join(
                str(t).lstrip("#").strip() for t in raw_tags if str(t).strip()
            )
            channel = str(self._cfg.get("channel") or "lifestyle")
            published = "true" if self._cfg.get("published", True) else "false"
            for_kids = "true" if self._cfg.get("is_created_for_kids", False) else "false"

            create_data: dict[str, Any] = {
                "url": uploaded_file_url,
                "title": title,
                "description": payload.text[: self.capabilities.max_characters],
                "channel": channel,
                "published": published,
                "is_created_for_kids": for_kids,
            }
            if clean_tags:
                create_data["tags"] = clean_tags

            create_resp = requests.post(
                f"{DAILYMOTION_API_BASE}/me/videos",
                headers=headers,
                data=create_data,
                timeout=self._timeout,
            )
            if create_resp.status_code >= 400:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"Dailymotion video publish failed ({create_resp.status_code}): {create_resp.text[:200]}",
                )
            created = create_resp.json()
            vid_id = created.get("id")
            if not vid_id:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error="Dailymotion /me/videos response missing video id",
                    raw_response=created,
                )

            video_url = f"https://www.dailymotion.com/video/{vid_id}"
            return PublishResult(
                platform="dailymotion",
                success=True,
                post_id=str(vid_id),
                url=video_url,
                verified=True,
                raw_response=created,
            )
        except AdapterError:
            raise
        except Exception as exc:
            return PublishResult(
                platform="dailymotion",
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        """Verify video record exists via Dailymotion API."""
        if not post_id:
            return False
        try:
            token = self._get_access_token()
            resp = requests.get(
                f"{DAILYMOTION_API_BASE}/video/{post_id}",
                params={"fields": "id,status,url"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
            if resp.status_code != 200:
                return False
            data = resp.json()
            return data.get("id") == post_id and data.get("status") not in ("deleted", "rejected")
        except Exception:
            return False
