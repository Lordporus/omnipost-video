"""X (Twitter) platform adapter supporting text, images, and .mp4 video uploads via CDP."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from adapters.base import (
    VIDEO_EXTENSIONS,
    AdapterError,
    MediaContractError,
    PlatformAdapter,
    PlatformCapabilities,
    PublishPayload,
    PublishResult,
)
from scripts import browser, post, settings
from scripts.browser import CDPError


class XAdapter(PlatformAdapter):
    """Adapter for X (Twitter) using Chrome/Edge DevTools Protocol automation."""

    def __init__(self, port: int | None = None):
        cfg = settings.load()
        browser_cfg = cfg.get("browser", {})
        self._port = port or int(browser_cfg.get("port", 9222) if isinstance(browser_cfg, dict) else 9222)

    @property
    def platform_name(self) -> str:
        return "x"

    @property
    def capabilities(self) -> PlatformCapabilities:
        limits = settings.limit()
        return PlatformCapabilities(
            max_characters=limits.get("chars", 280),
            supports_markdown=False,
            supports_images=True,
            max_images=4,
            supports_video=True,
            max_video_size_mb=512,
            supported_video_extensions=(".mp4", ".mov"),
            supports_pdf_carousel=False,
            requires_public_image_url=False,
        )

    def check_session(self) -> dict[str, Any]:
        """Check active session for X via CDP."""
        try:
            info = asyncio.run(post.session_info())
            handle = info.get("handle")
            return {
                "ok": bool(handle),
                "platform": "x",
                "handle": handle,
                "tier": info.get("tier", "free"),
                "error": None if handle else "No active X session or handle found",
            }
        except Exception as exc:
            return {
                "ok": False,
                "platform": "x",
                "handle": None,
                "tier": "unknown",
                "error": str(exc),
            }

    def publish(self, payload: PublishPayload) -> PublishResult:
        """Publish text + video (.mp4) or images to X via CDP composer automation."""
        browser.ensure_chrome()
        is_video = payload.has_video()

        try:
            if is_video:
                video_candidates = payload.video_paths()
                if not video_candidates:
                    raise MediaContractError(
                        "X video payload has no video file path",
                        platform="x",
                        stage="media_contract",
                    )
                video_path = Path(video_candidates[0])
                if not video_path.exists():
                    raise MediaContractError(
                        f"X video file does not exist: {video_path}",
                        platform="x",
                        stage="media_contract",
                    )
                if video_path.suffix.lower() not in VIDEO_EXTENSIONS:
                    raise MediaContractError(
                        f"Unsupported X video format: {video_path.suffix}",
                        platform="x",
                        stage="media_contract",
                    )
                print(f"  [X] Uploading video {video_path.name}", file=sys.stderr, flush=True)
                res = asyncio.run(
                    post.do_post(
                        text=payload.text,
                        video=video_path,
                        kind="video",
                    )
                )
            else:
                media_paths = [Path(path) for path in payload.media_paths[: self.capabilities.max_images]]
                if len(media_paths) > 1:
                    print(
                        f"  [X] Attaching {len(media_paths)} images (cap {self.capabilities.max_images})",
                        file=sys.stderr,
                        flush=True,
                    )
                    res = asyncio.run(
                        post.do_post(
                            text=payload.text,
                            images=media_paths,
                        )
                    )
                else:
                    image_path: Path | None = media_paths[0] if media_paths else None
                    res = asyncio.run(
                        post.do_post(
                            text=payload.text,
                            image=image_path,
                        )
                    )

            posted = bool(res.get("posted"))
            submitted = bool(res.get("toast_sent"))
            success = posted or submitted
            err = res.get("error")
            if not success and not err:
                err = "Post submission failed or timed out"
            elif success and not posted:
                err = "Post was submitted, but timeline readback verification timed out"

            return PublishResult(
                platform="x",
                success=success,
                url=res.get("tweet_url"),
                verified=bool(res.get("verified")),
                error=err,
                raw_response=res,
            )
        except AdapterError:
            raise
        except (CDPError, OSError, asyncio.TimeoutError) as exc:
            return PublishResult(
                platform="x",
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        """Verify post is live by inspecting recent profile timeline."""
        try:
            head = post._norm(text_snippet)[:40]
            posts = asyncio.run(post._read_profile(target=head, wait=60.0))
            for p in posts:
                if head in post._norm(p.get("text", "")):
                    return True
            return False
        except (CDPError, OSError, asyncio.TimeoutError, ValueError):
            return False
