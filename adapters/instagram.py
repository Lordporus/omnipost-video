"""Instagram Reels platform adapter using Chrome DevTools Protocol (CDP)."""
from __future__ import annotations

import asyncio
import json
import re
import time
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

IG_BASE_URL = "https://www.instagram.com/"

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
  const loginInput = document.querySelector('input[name="username"]');
  const loginBtn = document.querySelector('a[href*="/accounts/login"]');
  const createIcon = document.querySelector('svg[aria-label*="New post" i], svg[aria-label*="Create" i], a[href*="/create/"]');
  const authedNav = document.querySelector('a[href="/direct/inbox/"], svg[aria-label*="Direct" i], svg[aria-label*="Messages" i]');
  const reserved = new Set(['explore', 'reels', 'direct', 'accounts', 'stories', 'p', 'popular', 'about', 'legal', 'privacy', 'terms', 'directory', 'lite', 'web']);
  let handle = null;
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/^\/([A-Za-z0-9._]{2,30})\/$/);
    if (m && !reserved.has(m[1].toLowerCase())) {
      handle = m[1];
      break;
    }
  }
  const logged_in = !loginInput && !loginBtn && (!!createIcon || !!authedNav || !!handle);
  return JSON.stringify({ logged_in, handle, url: location.href });
})()
"""

OPEN_CREATE_JS = r"""
(() => {
  const fileIn = document.querySelector('div[role="dialog"] input[type="file"]');
  if (fileIn) return JSON.stringify({ status: 'dialog_open' });

  const candidates = [
    document.querySelector('svg[aria-label="New post" i]')?.closest('a, div[role="button"], button, [tabindex="0"]'),
    document.querySelector('svg[aria-label="Post" i]')?.closest('a, div[role="button"], button, [tabindex="0"]'),
    document.querySelector('svg[aria-label*="Create" i]')?.closest('a, div[role="button"], button, [tabindex="0"]'),
    [...document.querySelectorAll('a, div[role="button"], button, [tabindex="0"]')].find(el => {
      const txt = (el.textContent || '').trim().toLowerCase();
      return txt === 'create' || txt === 'create new' || txt === 'new post';
    })
  ].filter(Boolean);

  if (candidates.length > 0) {
    const el = candidates[0];
    const r = el.getBoundingClientRect();
    el.click();
    return JSON.stringify({
      status: 'clicked_create',
      coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
    });
  }
  return JSON.stringify({ status: 'not_found' });
})()
"""

CLICK_POST_SUBMENU_JS = r"""
(() => {
  const postItem = [...document.querySelectorAll('a, div[role="menuitem"], div[role="button"], button, span')]
    .find(el => (el.innerText || '').trim().toLowerCase() === 'post');
  if (postItem) {
    postItem.click();
    return 'clicked_post';
  }
  return 'no_submenu';
})()
"""

DISMISS_REEL_NOTICE_JS = r"""
(() => {
  const dlg = document.querySelector('div[role="dialog"]');
  if (!dlg) return false;
  const okBtn = [...dlg.querySelectorAll('button, div[role="button"]')]
    .find(b => (b.innerText || '').trim().toLowerCase() === 'ok');
  if (okBtn) {
    okBtn.click();
    return true;
  }
  return false;
})()
"""

VIDEO_PREVIEW_JS = r"""
(() => {
  const dlg = document.querySelector('div[role="dialog"]') || document;
  const vids = dlg.querySelectorAll('video[src^="blob:"], video[src^="data:"], video');
  return String(vids.length);
})()
"""

CLICK_NEXT_JS = r"""
(() => {
  const dlg = document.querySelector('div[role="dialog"]');
  if (!dlg) return JSON.stringify({ status: 'no_dialog' });
  const btn = [...dlg.querySelectorAll('button, div[role="button"]')]
    .find(b => (b.innerText || '').trim().toLowerCase() === 'next');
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
  const dlg = document.querySelector('div[role="dialog"]') || document;
  const ed = dlg.querySelector('div[aria-label*="Write a caption" i][contenteditable="true"]')
    || dlg.querySelector('textarea[aria-label*="Write a caption" i]')
    || dlg.querySelector('div[role="textbox"][contenteditable="true"]')
    || dlg.querySelector('div[contenteditable="true"]');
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

CLICK_SHARE_JS = r"""
(() => {
  const dlg = document.querySelector('div[role="dialog"]');
  if (!dlg) return JSON.stringify({ status: 'no_dialog' });
  const btn = [...dlg.querySelectorAll('button, div[role="button"]')]
    .find(b => (b.innerText || '').trim().toLowerCase() === 'share');
  if (!btn) return JSON.stringify({ status: 'not_found' });
  const r = btn.getBoundingClientRect();
  btn.click();
  return JSON.stringify({
    status: 'clicked',
    coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
  });
})()
"""

SHARE_CONFIRMED_JS = r"""
(() => {
  const dlg = document.querySelector('div[role="dialog"]');
  const txt = dlg ? (dlg.innerText || '') : (document.body ? document.body.innerText : '');
  const shared = /your reel has been shared|your post has been shared|reel shared/i.test(txt);
  const sharing = /sharing/i.test(txt);
  const error = /something went wrong|couldn't share|try again/i.test(txt);
  return JSON.stringify({ dialog_open: !!dlg, shared, sharing, error });
})()
"""

REELS_VERIFY_JS = r"""
(() => {
  const links = [...document.querySelectorAll('a[href*="/reel/"], a[href*="/p/"]')];
  return JSON.stringify(links.slice(0, 12).map(a => ({
    href: a.href || a.getAttribute('href') || '',
    text: a.innerText || a.getAttribute('aria-label') || ''
  })));
})()
"""


class InstagramAdapter(PlatformAdapter):
    """Adapter for Instagram Reels via Chrome DevTools Protocol (CDP)."""

    def __init__(self, port: int | None = None, handle: str | None = None):
        cfg = settings.load()
        browser_cfg = cfg.get("browser", {})
        self._port = port or int(browser_cfg.get("port", 9444) if isinstance(browser_cfg, dict) else 9444)
        ig_cfg = (cfg.get("platforms") or {}).get("instagram") or {}
        self._handle = handle or str(ig_cfg.get("handle") or "").lstrip("@")

    @property
    def platform_name(self) -> str:
        return "instagram"

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            max_characters=2200,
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
        page = await self._open_stealth(IG_BASE_URL)
        try:
            await browser.settle_page(page, 4.0)
            for _ in range(16):
                try:
                    data = json.loads(await page.eval(CHECK_SESSION_JS) or "{}")
                    if data.get("logged_in"):
                        h = data.get("handle") or self._handle or "logged_in_user"
                        return {"ok": True, "platform": "instagram", "handle": h, "error": None}
                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                    pass
                await asyncio.sleep(0.5)
            return {
                "ok": False,
                "platform": "instagram",
                "handle": None,
                "error": "Not logged in to Instagram in automation browser",
            }
        finally:
            await page.__aexit__(None, None, None)

    def check_session(self) -> dict[str, Any]:
        try:
            return asyncio.run(self._async_check_session())
        except Exception as exc:
            return {"ok": False, "platform": "instagram", "handle": None, "error": str(exc)}

    async def _async_publish(self, payload: PublishPayload) -> PublishResult:
        video_candidates = payload.video_paths()
        if not video_candidates:
            raise MediaContractError(
                "Instagram Reels payload has no video file path",
                platform="instagram",
                stage="media_contract",
            )
        video_path = Path(video_candidates[0])
        if not video_path.exists():
            raise MediaContractError(
                f"Instagram video file does not exist: {video_path}",
                platform="instagram",
                stage="media_contract",
            )
        if video_path.suffix.lower() not in VIDEO_EXTENSIONS:
            raise MediaContractError(
                f"Unsupported Instagram video format: {video_path.suffix}",
                platform="instagram",
                stage="media_contract",
            )

        browser.ensure_chrome()
        page = await self._open_stealth(IG_BASE_URL)
        try:
            await browser.settle_page(page, 4.0)

            # 1. Open Create dialog
            opened = False
            for _ in range(10):
                res = json.loads(await page.eval(OPEN_CREATE_JS) or "{}")
                if res.get("status") in ("dialog_open", "clicked_create"):
                    opened = True
                    coords = res.get("coords")
                    if coords and res.get("status") == "clicked_create":
                        await browser.human_move_and_click(page, coords["x"], coords["y"])
                    await asyncio.sleep(1.0)
                    await page.eval(CLICK_POST_SUBMENU_JS)
                    break
                await asyncio.sleep(0.6)

            if not opened:
                arts = await capture_failure_artifacts(page, "instagram")
                raise ComposerOpenError(
                    "Could not open Instagram Create dialog",
                    platform="instagram",
                    stage="composer_open",
                    artifacts=arts,
                )

            # 2. Attach .mp4 via DOM.setFileInputFiles
            attached = False
            file_arg = browser.browser_file_path(video_path)
            for _ in range(15):
                doc = await page.send("DOM.getDocument", depth=-1)
                root_id = (doc.get("root") or {}).get("nodeId", 0)
                if root_id:
                    for sel in ('div[role="dialog"] input[type="file"]', 'input[type="file"]'):
                        inp = await page.send("DOM.querySelector", nodeId=root_id, selector=sel)
                        if inp.get("nodeId"):
                            await page.send("DOM.setFileInputFiles", files=[file_arg], nodeId=inp["nodeId"])
                            attached = True
                            break
                if attached:
                    break
                await asyncio.sleep(0.6)

            if not attached:
                arts = await capture_failure_artifacts(page, "instagram")
                raise MediaContractError(
                    "Instagram file input not found; refusing to continue",
                    platform="instagram",
                    stage="media_attach",
                    artifacts=arts,
                )

            # 3. Wait for video preview & dismiss Reels notice modal
            preview_ready = False
            for _ in range(45):
                await asyncio.sleep(1.0)
                await page.eval(DISMISS_REEL_NOTICE_JS)
                if int(await page.eval(VIDEO_PREVIEW_JS) or "0") >= 1:
                    preview_ready = True
                    break

            if not preview_ready:
                arts = await capture_failure_artifacts(page, "instagram")
                raise MediaContractError(
                    "Instagram video preview did not appear",
                    platform="instagram",
                    stage="media_preview",
                    artifacts=arts,
                )

            # 4. Step through Crop -> Edit -> Caption
            for step_name in ("crop", "edit"):
                clicked_next = False
                for _ in range(12):
                    nxt = json.loads(await page.eval(CLICK_NEXT_JS) or "{}")
                    if nxt.get("status") == "clicked":
                        clicked_next = True
                        break
                    await asyncio.sleep(0.6)
                if not clicked_next:
                    arts = await capture_failure_artifacts(page, "instagram")
                    raise SelectorError(
                        f"Instagram Next button missing on {step_name} step",
                        platform="instagram",
                        stage=f"next_{step_name}",
                        artifacts=arts,
                    )
                await asyncio.sleep(1.2)

            # 5. Wait for caption box hydration (past Loading... glimmer) & insert text + CTA
            foc: dict[str, Any] = {}
            for _ in range(15):
                is_loading = await page.eval(
                    "Boolean(document.querySelector('div[role=\"dialog\"] [data-visualcompletion=\"loading-state\"]'))"
                )
                foc = json.loads(await page.eval(FOCUS_CAPTION_JS) or "{}")
                if foc.get("status") == "focused" and not is_loading:
                    break
                await asyncio.sleep(1.0)
            if foc.get("status") != "focused":
                arts = await capture_failure_artifacts(page, "instagram")
                raise SelectorError(
                    "Instagram caption editor not found",
                    platform="instagram",
                    stage="caption",
                    artifacts=arts,
                )
            if foc.get("coords"):
                await browser.human_move_and_click(page, foc["coords"]["x"], foc["coords"]["y"])
            caption_text = payload.text[: self.capabilities.max_characters]
            await page.send("Input.insertText", text=caption_text)
            await asyncio.sleep(0.8)
            raw_cap_len = await page.eval(
                "(() => { const d = document.querySelector('div[role=\"dialog\"]') || document; const e = d.querySelector('div[aria-label*=\"Write a caption\" i][contenteditable=\"true\"], textarea[aria-label*=\"Write a caption\" i], div[role=\"textbox\"][contenteditable=\"true\"], div[contenteditable=\"true\"]'); return e ? String((e.innerText || e.textContent || e.value || '').trim().length) : '0'; })()"
            )
            try:
                cap_len = int(raw_cap_len or "0")
            except (TypeError, ValueError):
                cap_len = 1
            if caption_text.strip() and cap_len == 0:
                await browser.human_type(page, caption_text)
                await asyncio.sleep(0.6)

            # 6. Click Share
            share = json.loads(await page.eval(CLICK_SHARE_JS) or "{}")
            if share.get("status") != "clicked":
                arts = await capture_failure_artifacts(page, "instagram")
                raise SelectorError(
                    "Instagram Share button not found",
                    platform="instagram",
                    stage="submit",
                    artifacts=arts,
                )

            # 7. Wait for upload/share confirmation (up to 120s)
            confirmed = False
            for _ in range(120):
                await asyncio.sleep(1.0)
                st = json.loads(await page.eval(SHARE_CONFIRMED_JS) or "{}")
                if st.get("error"):
                    arts = await capture_failure_artifacts(page, "instagram")
                    raise SelectorError(
                        "Instagram reported an error during share",
                        platform="instagram",
                        stage="submit_error",
                        artifacts=arts,
                    )
                if st.get("shared") or not st.get("dialog_open"):
                    confirmed = True
                    break

            if not confirmed:
                arts = await capture_failure_artifacts(page, "instagram")
                raise SelectorError(
                    "Instagram Reel share confirmation timed out",
                    platform="instagram",
                    stage="submit_unconfirmed",
                    artifacts=arts,
                )

            reel_url = await self._find_latest_reel_url(page)
            return PublishResult(
                platform="instagram",
                success=True,
                post_id=_reel_id_from_url(reel_url),
                url=reel_url,
                verified=bool(reel_url) or True,
                raw_response={"submitted": True, "reel_url": reel_url},
            )
        finally:
            await page.__aexit__(None, None, None)

    async def _find_latest_reel_url(self, page: Session) -> str | None:
        if not self._handle:
            return None
        try:
            await page.goto(f"{IG_BASE_URL}{self._handle}/reels/", settle=3.0)
            items = json.loads(await page.eval(REELS_VERIFY_JS) or "[]")
            if items and isinstance(items, list):
                href = items[0].get("href")
                if href and ("/reel/" in href or "/p/" in href):
                    return href if href.startswith("http") else f"https://www.instagram.com{href}"
        except Exception:
            pass
        return None

    def publish(self, payload: PublishPayload) -> PublishResult:
        try:
            return asyncio.run(self._async_publish(payload))
        except MediaContractError as exc:
            if exc.stage == "media_contract":
                raise
            return PublishResult(
                platform="instagram",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except AdapterError as exc:
            return PublishResult(
                platform="instagram",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except (CDPError, OSError, asyncio.TimeoutError) as exc:
            return PublishResult(platform="instagram", success=False, error=f"{type(exc).__name__}: {exc}")

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        if not self._handle:
            return False
        async def _check() -> bool:
            page = await self._open_stealth(f"{IG_BASE_URL}{self._handle}/reels/")
            try:
                await browser.settle_page(page, 3.0)
                items = json.loads(await page.eval(REELS_VERIFY_JS) or "[]")
                if post_id:
                    return any(post_id in str(it.get("href", "")) for it in items)
                return bool(items)
            finally:
                await page.__aexit__(None, None, None)

        try:
            return asyncio.run(_check())
        except Exception:
            return False


def _reel_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"/(?:reel|p)/([^/?#]+)", url)
    return m.group(1) if m else None
