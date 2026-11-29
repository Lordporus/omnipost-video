"""Facebook Reels platform adapter (Page Reels default, Personal Profile fallback) via CDP."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from adapters.base import (
    VIDEO_EXTENSIONS,
    AdapterError,
    ComposerOpenError,
    MediaContractError,
    PlatformAdapter,
    PlatformCapabilities,
    PublishPayload,
    PublishResult,
    SelectorError,
    capture_failure_artifacts,
)
from scripts import browser, settings
from scripts.browser import CDPError, Session

FB_HOME_URL = "https://www.facebook.com/"
FB_REELS_CREATE_URL = "https://www.facebook.com/reels/create/"

STEALTH_JS = r"""
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => false, configurable: true });
  } catch (e) {}
  try {
    window.addEventListener('beforeunload', (e) => {
      e.stopImmediatePropagation();
      delete e['returnValue'];
    }, true);
    Object.defineProperty(window, 'onbeforeunload', { get: () => null, set: () => {}, configurable: true });
  } catch (e) {}
  window.chrome = window.chrome || { runtime: {} };
})()
"""

CHECK_SESSION_JS = r"""
(() => {
  const loginForm = document.querySelector('input[name="email"], input[name="pass"]');
  const nav = document.querySelector('[role="navigation"], [aria-label="Facebook"]');
  const accountBtn = document.querySelector('[aria-label*="Your profile" i], [aria-label*="Account" i]');
  const logged_in = !loginForm && (!!nav || !!accountBtn);
  return JSON.stringify({ logged_in, url: location.href, title: document.title });
})()
"""

SWITCH_PAGE_JS = r"""
((targetPage) => {
  if (!targetPage) return JSON.stringify({ status: 'no_target' });
  const targetLower = targetPage.toLowerCase();
  const profileBtn = document.querySelector('[aria-label*="Your profile" i], [aria-label*="Account" i]');
  if (profileBtn && (profileBtn.getAttribute('aria-label') || '').toLowerCase().includes(targetLower)) {
    return JSON.stringify({ status: 'already_active' });
  }
  const btns = [...document.querySelectorAll('[role="menuitem"], [role="button"], a, span')];
  const match = btns.find(el => (el.innerText || '').trim().toLowerCase() === targetLower);
  if (match) {
    match.click();
    return JSON.stringify({ status: 'switched' });
  }
  if (profileBtn) {
    profileBtn.click();
    return JSON.stringify({ status: 'opened_menu' });
  }
  return JSON.stringify({ status: 'not_visible' });
})(__TARGET_PAGE__)
"""

VIDEO_PREVIEW_JS = r"""
(() => {
  const vids = document.querySelectorAll('video[src^="blob:"], video[src^="data:"], video');
  return String(vids.length);
})()
"""

CLICK_NEXT_JS = r"""
(() => {
  const btn = [...document.querySelectorAll('div[role="button"], button')]
    .find(b => {
      const txt = (b.innerText || '').trim().toLowerCase();
      return txt === 'next' && b.getAttribute('aria-disabled') !== 'true' && !b.disabled;
    });
  if (!btn) return JSON.stringify({ status: 'not_found' });
  const r = btn.getBoundingClientRect();
  btn.click();
  return JSON.stringify({
    status: 'clicked',
    coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
  });
})()
"""

FOCUS_CAPTION_JS = r"""
(() => {
  const ed = document.querySelector('div[aria-label*="Describe your reel" i][contenteditable="true"]')
    || document.querySelector('div[aria-label*="Write a caption" i][contenteditable="true"]')
    || document.querySelector('div[role="textbox"][contenteditable="true"]')
    || document.querySelector('div[contenteditable="true"]');
  if (!ed) return JSON.stringify({ status: 'no_caption' });
  ed.scrollIntoView({ block: 'center' });
  const r = ed.getBoundingClientRect();
  ed.focus();
  ed.click();
  return JSON.stringify({
    status: 'focused',
    coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
  });
})()
"""

CLICK_PUBLISH_JS = r"""
(() => {
  const btn = [...document.querySelectorAll('div[role="button"], button')]
    .find(b => {
      const txt = (b.innerText || '').trim().toLowerCase();
      const disabled = b.getAttribute('aria-disabled') === 'true' || !!b.disabled;
      return !disabled && (txt === 'publish' || txt === 'share' || txt === 'post');
    });
  if (!btn) return JSON.stringify({ status: 'not_found' });
  const r = btn.getBoundingClientRect();
  btn.click();
  return JSON.stringify({
    status: 'clicked',
    label: (btn.innerText || '').trim(),
    coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
  });
})()
"""

PUBLISH_CONFIRMED_JS = r"""
(() => {
  const bodyTxt = document.body ? (document.body.innerText || '') : '';
  const url = location.href;
  const published = /your reel has been published|your reel is being processed|reel shared|published/i.test(bodyTxt)
    || !url.includes('/reels/create');
  const error = /something went wrong|couldn't publish|upload failed/i.test(bodyTxt);
  return JSON.stringify({ published, error, url });
})()
"""


class FacebookAdapter(PlatformAdapter):
    """Adapter for Facebook Reels via CDP (Page Reels default, Profile fallback)."""

    def __init__(self, port: int | None = None, page_name: str | None = None):
        cfg = settings.load()
        browser_cfg = cfg.get("browser", {})
        self._port = port or int(browser_cfg.get("port", 9444) if isinstance(browser_cfg, dict) else 9444)
        fb_cfg = (cfg.get("platforms") or {}).get("facebook") or {}
        self._page_name = (
            page_name
            if page_name is not None
            else str(fb_cfg.get("page_name") or "").strip()
        )

    @property
    def platform_name(self) -> str:
        return "facebook"

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            max_characters=5000,
            supports_markdown=False,
            supports_images=True,
            max_images=1,
            supports_video=True,
            max_video_size_mb=512,
            supported_video_extensions=(".mp4", ".mov"),
        )

    async def _open_stealth(self, url: str) -> Session:
        ws = await browser.open_page(url)
        sess = Session(ws)
        page = await sess.__aenter__()
        await page.send("Page.enable")
        await page.send("Runtime.enable")
        await page.send("Page.addScriptToEvaluateOnNewDocument", source=STEALTH_JS)
        await page.send("Page.navigate", url=url)
        return page

    async def _async_check_session(self) -> dict[str, Any]:
        browser.ensure_chrome()
        page = await self._open_stealth(FB_HOME_URL)
        try:
            await browser.settle_page(page, 4.0)
            for _ in range(16):
                try:
                    data = json.loads(await page.eval(CHECK_SESSION_JS) or "{}")
                    if data.get("logged_in"):
                        target = self._page_name or "personal_profile"
                        return {"ok": True, "platform": "facebook", "handle": target, "error": None}
                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                    pass
                await asyncio.sleep(0.5)
            return {
                "ok": False,
                "platform": "facebook",
                "handle": None,
                "error": "Not logged in to Facebook in automation browser",
            }
        finally:
            await page.__aexit__(None, None, None)

    def check_session(self) -> dict[str, Any]:
        try:
            return asyncio.run(self._async_check_session())
        except Exception as exc:
            return {"ok": False, "platform": "facebook", "handle": None, "error": str(exc)}

    async def _async_publish(self, payload: PublishPayload) -> PublishResult:
        video_candidates = payload.video_paths()
        if not video_candidates:
            raise MediaContractError(
                "Facebook Reels payload has no video file path",
                platform="facebook",
                stage="media_contract",
            )
        video_path = Path(video_candidates[0])
        if not video_path.exists():
            raise MediaContractError(
                f"Facebook video file does not exist: {video_path}",
                platform="facebook",
                stage="media_contract",
            )
        if video_path.suffix.lower() not in VIDEO_EXTENSIONS:
            raise MediaContractError(
                f"Unsupported Facebook video format: {video_path.suffix}",
                platform="facebook",
                stage="media_contract",
            )

        browser.ensure_chrome()
        page = await self._open_stealth(FB_REELS_CREATE_URL)
        try:
            await browser.settle_page(page, 4.0)

            # Optional best-effort Page context check/switch when page_name is set
            if self._page_name:
                sw_js = SWITCH_PAGE_JS.replace("__TARGET_PAGE__", json.dumps(self._page_name))
                sw_res = json.loads(await page.eval(sw_js) or "{}")
                if sw_res.get("status") == "opened_menu":
                    await asyncio.sleep(0.9)
                    await page.eval(sw_js)
                await asyncio.sleep(0.6)

            # 1. Attach .mp4 via DOM.setFileInputFiles
            attached = False
            file_arg = browser.browser_file_path(video_path)
            for _ in range(15):
                doc = await page.send("DOM.getDocument", depth=-1)
                root_id = (doc.get("root") or {}).get("nodeId", 0)
                if root_id:
                    for sel in ('input[type="file"][accept*="video"]', 'input[type="file"]'):
                        inp = await page.send("DOM.querySelector", nodeId=root_id, selector=sel)
                        if inp.get("nodeId"):
                            await page.send("DOM.setFileInputFiles", files=[file_arg], nodeId=inp["nodeId"])
                            attached = True
                            break
                if attached:
                    break
                await asyncio.sleep(0.6)

            if not attached:
                arts = await capture_failure_artifacts(page, "facebook")
                raise ComposerOpenError(
                    "Facebook Reels file input not found",
                    platform="facebook",
                    stage="composer_open",
                    artifacts=arts,
                )

            # 2. Wait for video preview
            preview_ready = False
            for _ in range(45):
                await asyncio.sleep(1.0)
                if int(await page.eval(VIDEO_PREVIEW_JS) or "0") >= 1:
                    preview_ready = True
                    break

            if not preview_ready:
                arts = await capture_failure_artifacts(page, "facebook")
                raise MediaContractError(
                    "Facebook Reels video preview did not load",
                    platform="facebook",
                    stage="media_preview",
                    artifacts=arts,
                )

            # 3. Advance Next if Reels wizard presents trim/audio steps before caption
            for _ in range(2):
                foc_check = json.loads(await page.eval(FOCUS_CAPTION_JS) or "{}")
                if foc_check.get("status") == "focused":
                    break
                nxt = json.loads(await page.eval(CLICK_NEXT_JS) or "{}")
                if nxt.get("status") == "clicked":
                    if nxt.get("coords"):
                        await browser.human_move_and_click(page, nxt["coords"]["x"], nxt["coords"]["y"])
                    await asyncio.sleep(1.2)
                else:
                    await asyncio.sleep(0.8)

            # 4. Focus caption box and insert text + CTA
            foc = json.loads(await page.eval(FOCUS_CAPTION_JS) or "{}")
            if foc.get("status") != "focused":
                arts = await capture_failure_artifacts(page, "facebook")
                raise SelectorError(
                    "Facebook Reels caption editor not found",
                    platform="facebook",
                    stage="caption",
                    artifacts=arts,
                )
            if foc.get("coords"):
                await browser.human_move_and_click(page, foc["coords"]["x"], foc["coords"]["y"])
            await page.eval("document.execCommand('selectAll', false, null)")
            await page.send("Input.insertText", text=payload.text[: self.capabilities.max_characters])
            await asyncio.sleep(0.8)

            # 5. Advance Next (Edit -> Settings) if needed, then click Publish / Share
            published_click = False
            for _ in range(30):
                pub = json.loads(await page.eval(CLICK_PUBLISH_JS) or "{}")
                if pub.get("status") == "clicked":
                    if pub.get("coords"):
                        await browser.human_move_and_click(page, pub["coords"]["x"], pub["coords"]["y"])
                    published_click = True
                    break
                nxt = json.loads(await page.eval(CLICK_NEXT_JS) or "{}")
                if nxt.get("status") == "clicked":
                    if nxt.get("coords"):
                        await browser.human_move_and_click(page, nxt["coords"]["x"], nxt["coords"]["y"])
                    await asyncio.sleep(1.5)
                    continue
                await asyncio.sleep(1.0)

            if not published_click:
                arts = await capture_failure_artifacts(page, "facebook")
                raise SelectorError(
                    "Facebook Reels Publish button not found or remained disabled",
                    platform="facebook",
                    stage="submit",
                    artifacts=arts,
                )

            # 6. Wait for publish confirmation (up to 120s)
            confirmed = False
            final_url: str | None = None
            for _ in range(120):
                await asyncio.sleep(1.0)
                conf = json.loads(await page.eval(PUBLISH_CONFIRMED_JS) or "{}")
                if conf.get("error"):
                    arts = await capture_failure_artifacts(page, "facebook")
                    raise SelectorError(
                        "Facebook reported an error publishing the Reel",
                        platform="facebook",
                        stage="submit_error",
                        artifacts=arts,
                    )
                if conf.get("published"):
                    confirmed = True
                    final_url = conf.get("url")
                    break

            if not confirmed:
                arts = await capture_failure_artifacts(page, "facebook")
                raise SelectorError(
                    "Facebook Reels publish confirmation timed out",
                    platform="facebook",
                    stage="submit_unconfirmed",
                    artifacts=arts,
                )

            if not final_url:
                try:
                    found_reel = await page.eval(
                        "(() => { const a = document.querySelector('a[href*=\"/reel/\"]'); return a ? a.href : ''; })()"
                    )
                    if isinstance(found_reel, str) and "/reel/" in found_reel:
                        final_url = found_reel
                except Exception:
                    pass

            mode = "page" if self._page_name else "profile"
            return PublishResult(
                platform="facebook",
                success=True,
                url=final_url if final_url and "/reel/" in final_url else None,
                verified=True,
                raw_response={"submitted": True, "target_mode": mode, "page_name": self._page_name or None},
            )
        finally:
            await page.__aexit__(None, None, None)

    def publish(self, payload: PublishPayload) -> PublishResult:
        try:
            return asyncio.run(self._async_publish(payload))
        except MediaContractError as exc:
            if exc.stage == "media_contract":
                raise
            return PublishResult(
                platform="facebook",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except AdapterError as exc:
            return PublishResult(
                platform="facebook",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except (CDPError, OSError, asyncio.TimeoutError) as exc:
            return PublishResult(platform="facebook", success=False, error=f"{type(exc).__name__}: {exc}")

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        if not post_id:
            return False
        async def _check() -> bool:
            page = await self._open_stealth(f"https://www.facebook.com/reel/{post_id}")
            try:
                await browser.settle_page(page, 3.0)
                txt = str(await page.eval("document.body ? document.body.innerText : ''") or "").lower()
                return "isn't available" not in txt and "not found" not in txt
            finally:
                await page.__aexit__(None, None, None)

        try:
            return asyncio.run(_check())
        except Exception:
            return False
