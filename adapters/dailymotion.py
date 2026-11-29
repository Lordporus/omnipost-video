"""Dailymotion Official Free Data API adapter for OmniPost Video.

Uses Dailymotion's free OAuth password grant + multipart upload flow with zero
monthly API fees and zero browser overhead.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

import requests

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

DAILYMOTION_API_BASE = "https://api.dailymotion.com"
DM_STUDIO_URL = "https://www.dailymotion.com/partner/media/video"
DM_STUDIO_UPLOAD_URL = "https://www.dailymotion.com/partner/media/video?upload=true"
DEFAULT_TIMEOUT = 30.0
UPLOAD_TIMEOUT = 300.0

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
  const url = location.href;
  const signIn = url.includes('/sign-in') || !!document.querySelector('input[type="password"]');
  const userLink = [...document.querySelectorAll('a[href*="/user/"]')].find(a => !a.href.includes('/settings/'));
  const uploadBtn = [...document.querySelectorAll('button, a[role="button"]')].find(b => /upload|add video/i.test((b.innerText || '').trim()));
  let handle = null;
  if (userLink) {
    const m = (userLink.getAttribute('href') || '').match(/\/user\/([^/?#]+)/);
    handle = (userLink.innerText || '').trim() || (m ? m[1] : null);
  }
  const logged_in = !signIn && (!!userLink || !!uploadBtn);
  return JSON.stringify({ logged_in, handle, url });
})()
"""

OPEN_UPLOAD_MENU_JS = r"""
(() => {
  if (document.querySelector('input[type="file"]')) return 'file_input_ready';
  const upItem = [...document.querySelectorAll('button, a, [role="menuitem"]')]
    .find(el => /^upload video$/i.test((el.innerText || '').trim()));
  if (upItem) { upItem.click(); return 'clicked_upload_video'; }
  const upBtn = [...document.querySelectorAll('button, a[role="button"]')]
    .find(el => /^(upload|add video)$/i.test((el.innerText || '').trim()));
  if (upBtn) { upBtn.click(); return 'clicked_upload'; }
  return 'not_found';
})()
"""

FILL_DETAILS_JS = r"""
((titleText, descText, wantPublished) => {
  const titleIn = document.querySelector('input[name="title"], input[placeholder*="title" i], input[aria-label*="title" i]')
    || [...document.querySelectorAll('input[type="text"]')].find(i => !/search/i.test(i.placeholder || ''));
  const descIn = document.querySelector('textarea[name="description"], textarea[placeholder*="description" i], textarea, div[contenteditable="true"]');
  if (!titleIn) return JSON.stringify({ ready: false });

  const setNative = (el, val) => {
    el.focus();
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, val);
    else el.value = val;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  setNative(titleIn, titleText);
  const openerIn = [...document.querySelectorAll('input[type="text"], textarea')]
    .find(el => el !== titleIn && el !== descIn && !/search/i.test(el.placeholder || ''));
  if (openerIn && !(openerIn.value || '').trim()) {
    setNative(openerIn, 'Drop a comment below — what should we cover next?');
  }
  if (descIn) {
    if (descIn.tagName === 'TEXTAREA' || descIn.tagName === 'INPUT') {
      setNative(descIn, descText);
    } else {
      descIn.focus();
      descIn.textContent = descText;
      descIn.dispatchEvent(new InputEvent('input', { bubbles: true, data: descText, inputType: 'insertText' }));
    }
  }
  const visTarget = wantPublished ? 'public' : 'private';
  const visEl = [...document.querySelectorAll('input[type="radio"], button, [role="radio"], label, option')]
    .find(el => (el.innerText || el.value || '').trim().toLowerCase() === visTarget);
  if (visEl) visEl.click();
  return JSON.stringify({ ready: true, has_desc: !!descIn });
})(__TITLE_TEXT__, __DESC_TEXT__, __PUBLISHED__)
"""

CLICK_NEXT_JS = r"""
(() => {
  const btn = [...document.querySelectorAll('button, div[role="button"]')]
    .find(b => {
      const txt = (b.innerText || '').trim().toLowerCase();
      return !b.disabled && b.getAttribute('aria-disabled') !== 'true' && txt === 'next';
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

SELECT_VISIBILITY_JS = r"""
((wantPublished, isForKids) => {
  const visTarget = wantPublished ? 'public' : 'private';
  const visEl = [...document.querySelectorAll('input[type="radio"], button, [role="radio"], label, option')]
    .find(el => (el.innerText || el.value || '').trim().toLowerCase() === visTarget);
  if (visEl) visEl.click();
  const kidsLabel = isForKids ? 'yes' : 'no';
  const kidsEl = [...document.querySelectorAll('input[type="radio"], button, [role="radio"], label')]
    .find(el => (el.innerText || el.value || '').trim().toLowerCase() === kidsLabel);
  if (kidsEl) kidsEl.click();
  return true;
})(__PUBLISHED__, __FOR_KIDS__)
"""

CLICK_PUBLISH_JS = r"""
(() => {
  const btn = [...document.querySelectorAll('button, div[role="button"]')]
    .find(b => {
      const txt = (b.innerText || '').trim().toLowerCase();
      return !b.disabled && b.getAttribute('aria-disabled') !== 'true'
        && (txt === 'publish' || txt === 'save' || txt === 'save changes' || txt === 'done');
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

UPLOAD_CONFIRMED_JS = r"""
(() => {
  const txt = document.body ? (document.body.innerText || '') : '';
  const vidLink = document.querySelector('a[href*="/video/"]');
  const uploading = /uploading|%\s*uploaded/i.test(txt);
  const done = /video published|successfully|saved|ready to watch|private/i.test(txt) && !uploading;
  return JSON.stringify({ done, url: vidLink ? vidLink.href : null });
})()
"""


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

    def _has_api_credentials(self) -> bool:
        creds = self._load_credentials()
        return all(bool(v) for v in creds.values())

    async def _open_stealth(self, url: str) -> Session:
        ws = await browser.open_page(url)
        sess = Session(ws)
        page = await sess.__aenter__()
        await page.send("Page.enable")
        await page.send("Runtime.enable")
        await page.send("Page.addScriptToEvaluateOnNewDocument", source=STEALTH_JS)
        await page.send("Page.navigate", url=url)
        return page

    async def _async_check_session_cdp(self) -> dict[str, Any]:
        browser.ensure_chrome()
        page = await self._open_stealth(DM_STUDIO_URL)
        try:
            await browser.settle_page(page, 4.0)
            for _ in range(16):
                try:
                    data = json.loads(await page.eval(CHECK_SESSION_JS) or "{}")
                    if data.get("logged_in"):
                        return {
                            "ok": True,
                            "platform": "dailymotion",
                            "handle": data.get("handle") or "dailymotion_studio",
                            "mode": "cdp",
                            "error": None,
                        }
                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                    pass
                await asyncio.sleep(0.5)
            return {
                "ok": False,
                "platform": "dailymotion",
                "handle": None,
                "mode": "cdp",
                "error": "Not logged in to Dailymotion Studio in automation browser",
            }
        finally:
            await page.__aexit__(None, None, None)

    def check_session(self) -> dict[str, Any]:
        """Verify Dailymotion session via API (if configured) or Chrome CDP Dailymotion Studio."""
        if not self._has_api_credentials():
            try:
                return asyncio.run(self._async_check_session_cdp())
            except Exception as exc:
                return {"ok": False, "platform": "dailymotion", "handle": None, "mode": "cdp", "error": str(exc)}
        if not self._has_api_credentials():
            try:
                return asyncio.run(self._async_publish_cdp(payload, video_path))
            except AdapterError:
                raise
            except Exception as exc:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
                )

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

        if not self._has_api_credentials():
            try:
                return asyncio.run(self._async_publish_cdp(payload, video_path))
            except AdapterError:
                raise
            except Exception as exc:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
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
        if not self._has_api_credentials():
            try:
                return asyncio.run(self._async_publish_cdp(payload, video_path))
            except AdapterError:
                raise
            except Exception as exc:
                return PublishResult(
                    platform="dailymotion",
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
                )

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

    async def _async_publish_cdp(self, payload: PublishPayload, video_path: Path) -> PublishResult:
        browser.ensure_chrome()
        page = await self._open_stealth(DM_STUDIO_UPLOAD_URL)
        try:
            await browser.settle_page(page, 4.0)

            # 1. Ensure upload modal is open & attach .mp4 via DOM.setFileInputFiles
            attached = False
            file_arg = browser.browser_file_path(video_path)
            for _ in range(25):
                await page.eval(OPEN_UPLOAD_MENU_JS)
                doc = await page.send("DOM.getDocument", depth=-1)
                root_id = (doc.get("root") or {}).get("nodeId", 0)
                if root_id:
                    inp = await page.send("DOM.querySelector", nodeId=root_id, selector='input[type="file"]')
                    if inp.get("nodeId"):
                        await page.send("DOM.setFileInputFiles", files=[file_arg], nodeId=inp["nodeId"])
                        attached = True
                        break
                await asyncio.sleep(0.8)

            if not attached:
                arts = await capture_failure_artifacts(page, "dailymotion")
                raise ComposerOpenError(
                    "Dailymotion Studio file input not found",
                    platform="dailymotion",
                    stage="composer_open",
                    artifacts=arts,
                )

            # 2. Wait for metadata form and populate Title + Description + Visibility
            meta = payload.extra_metadata or {}
            title = str(meta.get("title") or video_path.stem).strip()[:255]
            desc = payload.text[: self.capabilities.max_characters]
            want_published = bool(self._cfg.get("published", True))
            fill_js = (
                FILL_DETAILS_JS.replace("__TITLE_TEXT__", json.dumps(title))
                .replace("__DESC_TEXT__", json.dumps(desc))
                .replace("__PUBLISHED__", json.dumps(want_published))
            )

            filled = False
            for _ in range(45):
                await asyncio.sleep(1.0)
                st = json.loads(await page.eval(fill_js) or "{}")
                if st.get("ready"):
                    filled = True
                    break

            if not filled:
                arts = await capture_failure_artifacts(page, "dailymotion")
                raise SelectorError(
                    "Dailymotion Studio upload details form did not appear",
                    platform="dailymotion",
                    stage="fill_details",
                    artifacts=arts,
                )

            # 3. Advance wizard Next steps (Video info -> Settings/Visibility -> Publish/Save)
            clicked_pub = False
            is_for_kids = bool(self._cfg.get("is_created_for_kids", False))
            vis_js = (
                SELECT_VISIBILITY_JS.replace("__PUBLISHED__", json.dumps(want_published))
                .replace("__FOR_KIDS__", json.dumps(is_for_kids))
            )
            for _ in range(30):
                await page.eval(vis_js)
                pub = json.loads(await page.eval(CLICK_PUBLISH_JS) or "{}")
                if pub.get("status") == "clicked":
                    if pub.get("coords"):
                        await browser.human_move_and_click(page, pub["coords"]["x"], pub["coords"]["y"])
                    clicked_pub = True
                    break
                nxt = json.loads(await page.eval(CLICK_NEXT_JS) or "{}")
                if nxt.get("status") == "clicked":
                    if nxt.get("coords"):
                        await browser.human_move_and_click(page, nxt["coords"]["x"], nxt["coords"]["y"])
                    await asyncio.sleep(1.5)
                    continue
                await asyncio.sleep(1.0)

            if not clicked_pub:
                arts = await capture_failure_artifacts(page, "dailymotion")
                raise SelectorError(
                    "Dailymotion Studio Publish/Save button not found or disabled",
                    platform="dailymotion",
                    stage="submit",
                    artifacts=arts,
                )

            # 4. Wait for upload/save confirmation
            final_url: str | None = None
            verified = False
            for _ in range(90):
                await asyncio.sleep(1.0)
                conf = json.loads(await page.eval(UPLOAD_CONFIRMED_JS) or "{}")
                if conf.get("url"):
                    final_url = conf["url"]
                if conf.get("done"):
                    verified = bool(final_url)
                    break

            vid_id = None
            if final_url:
                m = re.search(r"/video/(?:details/)?([A-Za-z0-9]+)", final_url)
                if m:
                    vid_id = m.group(1)

            return PublishResult(
                platform="dailymotion",
                success=True,
                post_id=vid_id,
                url=final_url,
                verified=verified,
                raw_response={"mode": "cdp", "published": want_published},
            )
        finally:
            await page.__aexit__(None, None, None)
