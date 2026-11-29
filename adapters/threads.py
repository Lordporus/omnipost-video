"""Meta Threads platform adapter supporting text, images, and .mp4 videos via CDP.

Operates with stealth configurations (masking navigator.webdriver),
contenteditable DOM input injection, and native local media attachment,
eliminating the need for Meta developer API keys or public file hosting.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
import time
from typing import Any

from adapters.base import (
    VIDEO_EXTENSIONS,
    AdapterError,
    ComposerOpenError,
    PlatformAdapter,
    PlatformCapabilities,
    PublishPayload,
    PublishResult,
    SelectorError,
    capture_failure_artifacts,
)
from scripts import browser, settings
from scripts.browser import CDPError, Session

try:
    from scripts.errors import MediaContractError
except ImportError:
    from errors import MediaContractError

ROOT = Path(__file__).resolve().parent.parent

# Uploaded File objects surface as blob: URLs (img or video) until Threads stores them.
PREVIEW_COUNT_JS = """
(() => String(document.querySelectorAll('img[src^="blob:"], img[src^="data:"], video[src^="blob:"], video[src^="data:"], video source[src^="blob:"]').length))()
"""

POST_BUTTON_READY_JS = r"""
(() => {
  const ed = document.querySelector('div[contenteditable="true"][role="textbox"]')
    || document.querySelector('div[data-lexical-editor="true"]')
    || document.querySelector('div[contenteditable="true"]');
  if (!ed) return false;
  let n = ed;
  while (n && n !== document.body) {
    const postBtn = [...n.querySelectorAll('div[role="button"], button')]
      .find(b => (b.innerText || '').trim().toLowerCase() === 'post');
    if (postBtn) {
      return postBtn.getAttribute('aria-disabled') !== 'true' && !postBtn.disabled;
    }
    n = n.parentElement;
  }
  return false;
})()
"""

STEALTH_JS = r"""
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', {
      get: () => false,
      configurable: true,
    });
  } catch (e) {}
  try {
    window.addEventListener('beforeunload', (e) => {
      delete e['returnValue'];
    }, true);
    Object.defineProperty(window, 'onbeforeunload', {
      get: () => null,
      set: () => {},
      configurable: true,
    });
  } catch (e) {}
  window.chrome = window.chrome || { runtime: {} };
})()
"""

THREADS_BASE_URL = "https://www.threads.net/"

CHECK_SESSION_JS = r"""
(() => {
  const url = location.href;
  const loginBtn = document.querySelector('a[href*="/login"], button[type="button"][aria-label*="Log in"], [role="button"][aria-label*="Log in"]');
  const profileLink = document.querySelector('a[href*="/@"]') || document.querySelector('a[href*="/activity"]');
  const composeBtn = document.querySelector('div[role="button"][aria-label*="Create" i], div[role="button"][aria-label*="New thread" i], svg[aria-label*="Create" i], svg[aria-label*="New thread" i], a[href*="/compose"]');
  const navBar = document.querySelector('nav') || document.querySelector('div[role="navigation"]');

  let handle = null;
  if (profileLink && profileLink.href) {
    const m = profileLink.href.match(/@([a-zA-Z0-9_.-]+)/);
    if (m) handle = m[1];
  }

  if (!handle) {
    const allLinks = Array.from(document.querySelectorAll('a[href]')).map(a => a.getAttribute('href') || '');
    const userLink = allLinks.find(href => href.startsWith('/@') && !href.includes('/post/'));
    if (userLink) {
      handle = userLink.replace(/^\/@/, '').split('/')[0];
    }
  }

  const logged_in = !loginBtn && (!!profileLink || !!composeBtn || !!handle || (navBar && !loginBtn));

  return JSON.stringify({
    url: url,
    logged_in: logged_in,
    handle: handle,
    title: document.title
  });
})()
"""

TRIGGER_COMPOSER_JS = r"""
(() => {
  const existingEd = document.querySelector('div[contenteditable="true"]');
  if (existingEd && existingEd.offsetParent !== null) return 'already_open';

  const modalHeader = document.querySelector('div[role="menu"] h1');
  if (modalHeader && (modalHeader.innerText || '').toLowerCase().includes('new thread')) {
    return 'already_open';
  }

  const btn = document.querySelector('svg[aria-label*="Create" i]')?.closest('div[role="button"], a, button')
    || document.querySelector('svg[aria-label*="New thread" i]')?.closest('div[role="button"], a, button')
    || document.querySelector('div[role="button"][aria-label*="Create" i]')
    || document.querySelector('div[role="button"][aria-label*="New thread" i]')
    || document.querySelector('a[href*="/compose"]')
    || document.querySelector('div[aria-label*="Empty text field"]')
    || document.querySelector('div[role="button"][aria-label*="Start a thread" i]')
    || [...document.querySelectorAll('div[role="button"], button')].find(d => {
         const t = (d.innerText || '').toLowerCase();
         return t.includes('what’s new') || t.includes("what's new") || t.includes('start a thread') || t.includes('new thread');
       });
  if (btn) {
    btn.click();
    return 'clicked';
  }
  return 'not_found';
})()
"""

HYDRATED_JS = r"""
(() => {
  const loading = /Loading\.\.\./i.test(document.body ? document.body.innerText : '');
  const btn = document.querySelector('div[aria-label="New thread"]')
    || document.querySelector('svg[aria-label*="Create" i]');
  return JSON.stringify({loading: loading, button: !!btn});
})()
"""

FOCUS_EDITOR_JS = r"""(() => {
  const ed = document.querySelector('div[contenteditable="true"][role="textbox"]')
    || document.querySelector('div[data-lexical-editor="true"]')
    || document.querySelector('div.notranslate[contenteditable="true"]')
    || document.querySelector('div[role="combobox"][contenteditable="true"]')
    || document.querySelector('div[contenteditable="true"]')
    || document.querySelector('div[role="textbox"]')
    || document.querySelector('p[data-placeholder*="thread" i]');
  if (!ed) return JSON.stringify({status: 'no_editor'});

  ed.scrollIntoView({block: 'center', inline: 'nearest'});
  const r = ed.getBoundingClientRect();
  const coords = {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};

  ed.focus();
  try {
    ed.click();
    ed.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true, clientX: coords.x, clientY: coords.y, view: window}));
    ed.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true, clientX: coords.x, clientY: coords.y, view: window}));
    ed.dispatchEvent(new Event('focus', { bubbles: true }));
    const range = document.createRange();
    range.selectNodeContents(ed);
    range.collapse(false);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  } catch (e) {}

  const active = document.activeElement === ed;
  return JSON.stringify({
    status: active ? 'focused' : 'unfocused',
    coords: coords,
    is_active: active
  });
})()
"""

SUBMIT_POST_JS = r"""
(() => {
  const ed = document.querySelector('div[contenteditable="true"][role="textbox"]')
    || document.querySelector('div[data-lexical-editor="true"]')
    || document.querySelector('div[contenteditable="true"]');
  if (!ed) return JSON.stringify({error: 'no_editor'});
  const r = ed.getBoundingClientRect();
  if (!r.width || !r.height) return JSON.stringify({error: 'composer_not_laid_out'});
  let n = ed;
  while (n && n !== document.body) {
    const postBtn = [...n.querySelectorAll('div[role="button"], button')]
      .find(b => (b.innerText || '').trim().toLowerCase() === 'post');
    if (postBtn) {
      postBtn.click();
      return JSON.stringify({clicked: true});
    }
    n = n.parentElement;
  }
  return JSON.stringify({error: 'post_btn_not_found'});
})()
"""

SUBMIT_CONFIRMED_JS = r"""
(() => {
  const ed = document.querySelector('div[contenteditable="true"][role="textbox"]')
    || document.querySelector('div[contenteditable="true"]');
  const toasts = [...document.querySelectorAll('div[role="alert"], [data-testid*="toast"], [class*="toast"], [class*="Toast"], [role="status"]')];
  const toastText = toasts.map(t => t.innerText || '').join(' ');

  const isPosting = /posting|uploading|processing/i.test(toastText);
  const isPosted = /posted|sent|shared/i.test(toastText) || /\/post\//.test(toastText);

  return JSON.stringify({
    editor_open: !!ed,
    posting: isPosting,
    posted: isPosted,
  });
})()
"""

THREADS_PERMALINK_JS = r"""
(() => {
  const absolute = (href) => {
    try { return new URL(href, location.href).href; } catch (e) { return href; }
  };
  const postHref = (anchor) => {
    const href = anchor.getAttribute('href') || anchor.href || '';
    return /\/post\//.test(href) ? absolute(href) : null;
  };

  const toastScopes = [
    'div[role="alert"]',
    '[data-testid*="toast"]',
    '[class*="toast"]',
    '[class*="Toast"]'
  ];
  for (const scopeSelector of toastScopes) {
    for (const scope of document.querySelectorAll(scopeSelector)) {
      for (const anchor of scope.querySelectorAll('a[href*="/post/"]')) {
        const href = postHref(anchor);
        if (href) return href;
      }
    }
  }

  const activityScopes = [
    'div[data-pressable-container="true"]',
    'article'
  ];
  for (const scopeSelector of activityScopes) {
    for (const scope of document.querySelectorAll(scopeSelector)) {
      for (const anchor of scope.querySelectorAll('a[href*="/post/"]')) {
        const href = postHref(anchor);
        if (href) return href;
      }
    }
  }
  return null;
})()
"""

THREADS_VERIFY_JS = r"""
(() => {
  const root = document.querySelector('main') || document;
  const posts = [...root.querySelectorAll('article, div[data-pressable-container="true"]')];
  return JSON.stringify(posts.slice(0, 25).map(p => (p.innerText || '')));
})()
"""


def _extract_permalink(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if not text or text.lower() in {"null", "none", "undefined"}:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, (dict, list, str)):
            found = _extract_permalink(parsed)
            if found:
                return found
        return text if "/post/" in text else None
    if isinstance(value, dict):
        for key in ("url", "permalink", "href", "post_url"):
            found = _extract_permalink(value.get(key))
            if found:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _extract_permalink(item)
            if found:
                return found
    return None


def _post_id_from_permalink(url: str | None) -> str | None:
    if not url:
        return None
    match = re.search(r"/post/([^/?#]+)", url)
    return match.group(1) if match else None


def _threads_focus_data(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return {"status": text}
        if isinstance(parsed, dict):
            return parsed
        return {"status": str(parsed)}
    return {}


class ThreadsAdapter(PlatformAdapter):
    """Adapter for Meta Threads using Chrome/Edge DevTools Protocol automation."""

    def __init__(self, port: int | None = None, handle: str | None = None):
        cfg = settings.load()
        browser_cfg = cfg.get("browser", {})
        self._port = port or int(browser_cfg.get("port", 9444) if isinstance(browser_cfg, dict) else 9444)
        threads_cfg = cfg.get("platforms", {}).get("threads", {})
        self._handle = handle or threads_cfg.get("handle", "")

    @property
    def platform_name(self) -> str:
        return "threads"

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            max_characters=500,
            supports_markdown=False,
            supports_images=True,
            max_images=10,
            supports_video=True,
            max_video_size_mb=512,
            supported_video_extensions=(".mp4", ".mov"),
            supports_pdf_carousel=False,
            requires_public_image_url=False,
        )

    def get_base_url(self) -> str:
        cfg = settings.load()
        explicit = cfg.get("platforms", {}).get("threads", {}).get("base_url")
        if explicit and explicit.strip():
            base = explicit.strip()
            return base if base.endswith("/") else f"{base}/"

        if browser.alive():
            try:
                for t in browser.list_tabs():
                    url = t.get("url", "").lower()
                    if "threads.com" in url:
                        return "https://www.threads.com/"
                    if "threads.net" in url:
                        return "https://www.threads.net/"
            except (CDPError, OSError, ValueError):
                pass

        return THREADS_BASE_URL

    async def _open_stealth(self, url: str) -> Session:
        ws = await browser.open_page(url)
        sess = Session(ws)
        page = await sess.__aenter__()
        await page.send("Page.enable")
        await page.send("Runtime.enable")
        await page.send(
            "Page.addScriptToEvaluateOnNewDocument",
            source=STEALTH_JS + "\nwindow.addEventListener('beforeunload', (e) => { e.stopImmediatePropagation(); }, true);\n",
        )
        await page.send("Page.navigate", url=url)
        return page

    async def _attach_media(
        self,
        page: Session,
        file_paths: list[Path] | Path,
        is_video: bool = False,
    ) -> bool:
        """Attach images or .mp4 video to Threads composer via CDP DOM file input."""
        paths = [file_paths] if isinstance(file_paths, Path) else file_paths
        valid_files = [browser.browser_file_path(p) for p in paths if p.exists()]
        if not valid_files:
            return False

        if not is_video:
            is_video = any(Path(p).suffix.lower() in VIDEO_EXTENSIONS for p in paths)

        selectors = (
            ['input[type="file"][accept*="video"]', 'input[type="file"][accept*="mp4"]', 'input[type="file"]']
            if is_video
            else ['input[type="file"][accept*="image"]', 'input[type="file"]']
        )
        preview_polls = 90 if is_video else 12
        poll_sleep = 1.0 if is_video else 0.5

        for _ in range(12):
            try:
                doc = await page.send("DOM.getDocument", depth=-1)
                root_id = doc.get("root", {}).get("nodeId", 0)
                if not root_id:
                    await asyncio.sleep(0.5)
                    continue

                for sel in selectors:
                    try:
                        inp = await page.send(
                            "DOM.querySelector",
                            nodeId=root_id,
                            selector=sel,
                        )
                        node_id = inp.get("nodeId")
                        if node_id:
                            await page.send(
                                "DOM.setFileInputFiles",
                                files=valid_files,
                                nodeId=node_id,
                            )
                            for _ in range(preview_polls):
                                await asyncio.sleep(poll_sleep)
                                try:
                                    seen = int(await page.eval(PREVIEW_COUNT_JS) or "0")
                                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                                    seen = 0
                                if seen >= len(valid_files):
                                    if is_video:
                                        try:
                                            btn_ready = bool(await page.eval(POST_BUTTON_READY_JS))
                                        except (CDPError, OSError, asyncio.TimeoutError):
                                            btn_ready = True
                                        if not btn_ready:
                                            continue
                                    return True
                            return False
                    except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                        continue
            except (CDPError, OSError, ValueError):
                pass
            await asyncio.sleep(0.5)

        return False

    async def _async_check_session(self) -> dict[str, Any]:
        browser.ensure_chrome()
        base_url = self.get_base_url()
        page = await self._open_stealth(base_url)
        try:
            await browser.settle_page(page, 4.0)
            logged_in = False
            h = None
            for _ in range(20):
                try:
                    res_str = await page.eval(CHECK_SESSION_JS)
                    data = json.loads(res_str or "{}")
                    if data.get("logged_in"):
                        logged_in = True
                        h = data.get("handle") or self._handle
                        break
                except (CDPError, OSError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(0.5)

            return {
                "ok": logged_in,
                "platform": "threads",
                "handle": h or ("logged_in_user" if logged_in else None),
                "error": None if logged_in else "Not logged in to Threads in automation browser window",
            }
        finally:
            await page.__aexit__(None, None, None)

    def check_session(self) -> dict[str, Any]:
        try:
            return asyncio.run(self._async_check_session())
        except (AdapterError, CDPError, OSError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
            return {
                "ok": False,
                "platform": "threads",
                "handle": None,
                "error": str(exc),
            }

    def _profile_url(self) -> str:
        base = self.get_base_url().rstrip("/")
        clean_h = self._handle.lstrip("@") if self._handle else ""
        return f"{base}/@{clean_h}" if clean_h else f"{base}/"

    def _is_own_permalink(self, url: str | None) -> bool:
        if not url:
            return False
        handle = (self._handle or "").lstrip("@").strip()
        if not handle:
            return False
        return bool(re.search(rf"/@{re.escape(handle)}/post/", url, re.IGNORECASE))

    async def _poll_for_permalink(
        self,
        page: Session,
        attempts: int = 5,
        interval: float = 1.2,
    ) -> str | None:
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(interval)
            try:
                raw = await page.eval(THREADS_PERMALINK_JS)
            except (CDPError, OSError, asyncio.TimeoutError):
                raw = None
            permalink = _extract_permalink(raw)
            if permalink and self._is_own_permalink(permalink):
                return permalink
        return None

    async def _async_publish(self, payload: PublishPayload) -> PublishResult:
        browser.ensure_chrome()
        base_url = self.get_base_url()
        is_video = payload.has_video()
        page = await self._open_stealth(base_url)
        try:
            await browser.settle_page(page, 4.0)

            hydrated = False
            st: dict[str, Any] = {}
            for _ in range(60):
                st = _threads_focus_data(await page.eval(HYDRATED_JS))
                if st.get("button") and not st.get("loading"):
                    hydrated = True
                    break
                await asyncio.sleep(0.5)

            if not hydrated:
                arts = await capture_failure_artifacts(page, "threads")
                raise ComposerOpenError(
                    "Threads did not finish hydrating: "
                    f"state={st!r}, screenshot={arts.get('screenshot')}",
                    platform="threads",
                    stage="hydration",
                    context={"state": st},
                    artifacts=arts,
                )

            trig = "not_found"
            foc_data: dict[str, Any] = {}
            for _ in range(3):
                trig = await page.eval(TRIGGER_COMPOSER_JS)
                if trig not in ("clicked", "already_open"):
                    await asyncio.sleep(0.5)
                    continue
                for _ in range(30):
                    await asyncio.sleep(1.0)
                    foc_data = _threads_focus_data(await page.eval(FOCUS_EDITOR_JS))
                    if foc_data.get("status") == "focused":
                        break
                if foc_data.get("status") == "focused":
                    break

            if trig not in ("clicked", "already_open"):
                arts = await capture_failure_artifacts(page, "threads")
                raise ComposerOpenError(
                    "Could not find or open the Threads composer: "
                    f"trigger={trig!r}, screenshot={arts.get('screenshot')}",
                    platform="threads",
                    stage="composer_open",
                    selectors=[
                        'svg[aria-label*="Create" i]',
                        'div[role="button"][aria-label*="New thread" i]',
                        'a[href*="/compose"]',
                    ],
                    context={"trigger": trig},
                    artifacts=arts,
                )

            if foc_data.get("status") != "focused":
                arts = await capture_failure_artifacts(page, "threads")
                raise ComposerOpenError(
                    "Could not focus the Threads composer editor: "
                    f"status={foc_data.get('status')!r}, screenshot={arts.get('screenshot')}",
                    platform="threads",
                    stage="composer_ready",
                    selector='div[contenteditable="true"][role="textbox"]',
                    context={"focus": foc_data},
                    artifacts=arts,
                )

            coords = foc_data.get("coords")
            if coords and isinstance(coords, dict):
                cx, cy = coords.get("x", 0), coords.get("y", 0)
                if cx > 0 and cy > 0:
                    try:
                        await page.send(
                            "Input.dispatchMouseEvent",
                            type="mousePressed",
                            x=cx,
                            y=cy,
                            button="left",
                            clickCount=1,
                        )
                        await page.send(
                            "Input.dispatchMouseEvent",
                            type="mouseReleased",
                            x=cx,
                            y=cy,
                            button="left",
                            clickCount=1,
                        )
                    except (CDPError, OSError, asyncio.TimeoutError):
                        pass

            await page.send("Input.insertText", text=payload.text)
            await asyncio.sleep(1.0)

            if payload.media_paths:
                attached = await self._attach_media(page, payload.media_paths, is_video=is_video)
                if not attached:
                    kind_label = "video" if is_video else "image"
                    raise MediaContractError(
                        f"Threads {kind_label} attach failed; refusing to publish text-only",
                        platform="threads",
                        stage="media_attach",
                        context={"paths": [str(p) for p in payload.media_paths], "is_video": is_video},
                    )
                await asyncio.sleep(2.0)

            sub_res_str = await page.eval(SUBMIT_POST_JS)
            sub_res = json.loads(sub_res_str or "{}")
            if sub_res.get("error"):
                arts = await capture_failure_artifacts(page, "threads")
                raise SelectorError(
                    f"Threads post submission error: {sub_res.get('error')}",
                    platform="threads",
                    stage="submit",
                    selector='div[role="button"][aria-label*="Post"]',
                    context={"submit": sub_res},
                    artifacts=arts,
                )

            confirmed = False
            confirm_state: dict[str, Any] = {}
            saw_posting = False
            max_checks = 90 if is_video else 45
            extended_max = 150 if is_video else 90
            checks = 0
            while checks < max_checks:
                checks += 1
                await asyncio.sleep(1.0)
                try:
                    confirm_state = json.loads(await page.eval(SUBMIT_CONFIRMED_JS) or "{}")
                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                    confirm_state = {}

                if confirm_state.get("posting") is True:
                    if not saw_posting:
                        saw_posting = True
                        max_checks = extended_max
                    continue

                if confirm_state.get("posted") is True or confirm_state.get("editor_open") is False:
                    confirmed = True
                    break

            if not confirmed and confirm_state.get("editor_open") is False:
                confirmed = True
            if not confirmed:
                arts = await capture_failure_artifacts(page, "threads")
                raise SelectorError(
                    "Threads submit was not confirmed (composer still open or upload stalled)",
                    platform="threads",
                    stage="submit_unconfirmed",
                    context={"confirm": confirm_state},
                    artifacts=arts,
                )

            permalink = await self._poll_for_permalink(page)
            verified = bool(permalink)
            verification_source = "permalink" if permalink else None
            if not permalink:
                verified = await self._async_verify(None, payload.text)
                verification_source = "readback" if verified else "unverified"
                if verified:
                    try:
                        await page.send("Page.navigate", url=self._profile_url())
                        await asyncio.sleep(2.5)
                        found_href = await page.eval(
                            "(() => { const a = document.querySelector('a[href*=\"/post/\"]'); return a ? a.href : ''; })()"
                        )
                        if isinstance(found_href, str) and "/post/" in found_href:
                            permalink = found_href
                    except Exception:
                        pass

            profile_url = self._profile_url()
            raw_response: dict[str, Any] = {
                "submitted": True,
                "profile_url": profile_url,
                "verification_source": verification_source,
                "is_video": is_video,
            }
            if permalink:
                raw_response["permalink"] = permalink

            return PublishResult(
                platform="threads",
                success=True,
                post_id=_post_id_from_permalink(permalink),
                url=permalink,
                verified=verified,
                raw_response=raw_response,
            )
        finally:
            try:
                await page.eval("window.onbeforeunload = null;")
            except Exception:
                pass
            await page.__aexit__(None, None, None)

    def publish(self, payload: PublishPayload) -> PublishResult:
        try:
            return asyncio.run(self._async_publish(payload))
        except AdapterError as exc:
            return PublishResult(
                platform="threads",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
                raw_response={
                    "error_type": type(exc).__name__,
                    "platform": exc.platform,
                    "stage": exc.stage,
                    "context": dict(exc.context),
                },
            )
        except (CDPError, OSError, asyncio.TimeoutError) as exc:
            return PublishResult(
                platform="threads",
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

    async def _async_verify(self, post_id: str | None, text_snippet: str) -> bool:
        target_url = self._profile_url()
        try:
            page = await self._open_stealth(target_url)
            try:
                deadline = time.time() + 30.0
                norm_snippet = re.sub(r"\s+", " ", text_snippet[:35]).strip().lower()

                attempt = 0
                while time.time() < deadline:
                    if attempt > 0:
                        try:
                            await page.send("Page.reload", ignoreCache=True)
                        except (CDPError, OSError, asyncio.TimeoutError):
                            pass
                    attempt += 1
                    await browser.settle_page(page, 2.0)
                    try:
                        raw = await page.eval(THREADS_VERIFY_JS)
                        posts = json.loads(raw or "[]")
                    except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                        posts = []
                    if not isinstance(posts, list):
                        posts = []

                    for p_text in posts:
                        if norm_snippet in re.sub(r"\s+", " ", str(p_text)).lower():
                            return True
                    await asyncio.sleep(1.5)
                return False
            finally:
                await page.__aexit__(None, None, None)
        except (CDPError, OSError, asyncio.TimeoutError):
            return False

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        return asyncio.run(self._async_verify(post_id, text_snippet))
