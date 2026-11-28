"""YouTube Studio (Shorts) platform adapter using Chrome DevTools Protocol (CDP)."""
from __future__ import annotations

import asyncio
import json
import re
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

YT_STUDIO_URL = "https://studio.youtube.com/"

STEALTH_JS = r"""
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => false, configurable: true });
  } catch (e) {}
  window.chrome = window.chrome || { runtime: {} };
})()
"""

CHECK_SESSION_JS = r"""
(() => {
  const url = location.href;
  const onLogin = url.includes('accounts.google.com') || !!document.querySelector('input[type="email"]');
  const createBtn = document.querySelector('#create-icon, ytcp-button#create-icon, button[aria-label*="Create" i]');
  const entityEl = document.querySelector('#entity-name, .channel-name');
  const channel = entityEl ? (entityEl.innerText || '').trim() : null;
  const logged_in = !onLogin && (!!createBtn || !!channel);
  return JSON.stringify({ logged_in, channel, url });
})()
"""

OPEN_UPLOAD_DIALOG_JS = r"""
(() => {
  const picker = document.querySelector('ytcp-uploads-file-picker input[type="file"], ytcp-uploads-dialog input[type="file"]');
  if (picker) return JSON.stringify({ status: 'picker_open' });

  const createBtn = document.querySelector('#create-icon, ytcp-button#create-icon, button[aria-label*="Create" i]');
  if (!createBtn) return JSON.stringify({ status: 'no_create_btn' });
  const r = createBtn.getBoundingClientRect();
  createBtn.click();
  return JSON.stringify({
    status: 'clicked_create',
    coords: r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) } : null
  });
})()
"""

CLICK_UPLOAD_MENU_JS = r"""
(() => {
  const item = document.querySelector('#text-item-0')
    || [...document.querySelectorAll('tp-yt-paper-item, ytcp-text-menu yt-formatted-string, [role="menuitem"]')]
      .find(el => /upload video/i.test(el.innerText || ''));
  if (item) {
    item.click();
    return 'clicked_upload';
  }
  return 'not_found';
})()
"""

DETAILS_READY_JS = r"""
(() => {
  const dlg = document.querySelector('ytcp-uploads-dialog');
  if (!dlg) return JSON.stringify({ ready: false });
  const boxes = [...dlg.querySelectorAll('#textbox[contenteditable="true"], div#textbox')];
  const urlAnchor = dlg.querySelector('a[href*="youtu.be/"], a[href*="youtube.com/shorts/"], span.video-url-fadeable a');
  return JSON.stringify({
    ready: boxes.length >= 2,
    box_count: boxes.length,
    video_url: urlAnchor ? (urlAnchor.href || urlAnchor.innerText || '').trim() : null
  });
})()
"""

FILL_DETAILS_JS = r"""
((titleText, descText, madeForKids) => {
  const dlg = document.querySelector('ytcp-uploads-dialog');
  if (!dlg) return JSON.stringify({ error: 'no_dialog' });
  const boxes = [...dlg.querySelectorAll('#textbox[contenteditable="true"], div#textbox')];
  if (boxes.length < 2) return JSON.stringify({ error: 'missing_textboxes' });

  const setBox = (el, val) => {
    el.focus();
    try {
      document.execCommand('selectAll', false, null);
      if (!document.execCommand('insertText', false, val)) {
        el.textContent = val;
      }
    } catch (_) {
      el.textContent = val;
    }
    el.dispatchEvent(new InputEvent('input', { bubbles: true, data: val, inputType: 'insertText' }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  setBox(boxes[0], titleText);
  setBox(boxes[1], descText);

  const kidsName = madeForKids ? 'VIDEO_MADE_FOR_KIDS_MFK' : 'VIDEO_MADE_FOR_KIDS_NOT_MFK';
  const radio = dlg.querySelector(`tp-yt-paper-radio-button[name="${kidsName}"]`)
    || dlg.querySelector(`[name="${kidsName}"]`);
  if (radio) radio.click();

  const urlAnchor = dlg.querySelector('a[href*="youtu.be/"], a[href*="youtube.com/shorts/"]');
  return JSON.stringify({
    ok: true,
    title_len: (boxes[0].innerText || boxes[0].textContent || '').trim().length,
    desc_len: (boxes[1].innerText || boxes[1].textContent || '').trim().length,
    kids_selected: !!radio,
    video_url: urlAnchor ? (urlAnchor.href || '').trim() : null
  });
})(__TITLE_TEXT__, __DESC_TEXT__, __MADE_FOR_KIDS__)
"""

CLICK_NEXT_JS = r"""
(() => {
  const dlg = document.querySelector('ytcp-uploads-dialog');
  if (!dlg) return 'no_dialog';
  const btn = dlg.querySelector('#next-button');
  if (!btn) return 'no_next_btn';
  if (btn.getAttribute('disabled') !== null || btn.getAttribute('aria-disabled') === 'true') {
    return 'disabled';
  }
  btn.click();
  return 'clicked';
})()
"""

SET_VISIBILITY_AND_DONE_JS = r"""
((visName) => {
  const dlg = document.querySelector('ytcp-uploads-dialog');
  if (!dlg) return JSON.stringify({ error: 'no_dialog' });
  const radio = dlg.querySelector(`tp-yt-paper-radio-button[name="${visName}"]`)
    || dlg.querySelector(`[name="${visName}"]`);
  if (radio) radio.click();

  const urlAnchor = dlg.querySelector('a[href*="youtu.be/"], a[href*="youtube.com/shorts/"]');
  const progressEl = dlg.querySelector('.progress-label, ytcp-video-upload-progress');
  const progressText = progressEl ? (progressEl.innerText || '') : '';
  const stillUploading = /uploading\s+\d+%/i.test(progressText);

  const doneBtn = dlg.querySelector('#done-button');
  const doneDisabled = doneBtn
    ? (doneBtn.getAttribute('disabled') !== null || doneBtn.getAttribute('aria-disabled') === 'true')
    : true;
  if (doneBtn && !doneDisabled && !stillUploading) {
    doneBtn.click();
    return JSON.stringify({
      clicked_done: true,
      video_url: urlAnchor ? (urlAnchor.href || '').trim() : null
    });
  }
  return JSON.stringify({
    clicked_done: false,
    still_uploading: stillUploading,
    done_disabled: doneDisabled,
    video_url: urlAnchor ? (urlAnchor.href || '').trim() : null
  });
})(__VIS_NAME__)
"""

PUBLISH_CONFIRMED_JS = r"""
(() => {
  const bodyTxt = document.body ? (document.body.innerText || '') : '';
  const dlg = document.querySelector('ytcp-uploads-still-processing-dialog, ytcp-video-share-dialog');
  const urlAnchor = document.querySelector('ytcp-video-share-dialog a[href*="youtu.be/"], ytcp-video-share-dialog a[href*="youtube.com/"]');
  const done = !!dlg || /video published|finished processing|upload complete/i.test(bodyTxt);
  const uploadDlgOpen = !!document.querySelector('ytcp-uploads-dialog');
  return JSON.stringify({
    done: done || !uploadDlgOpen,
    video_url: urlAnchor ? (urlAnchor.href || '').trim() : null
  });
})()
"""


def _yt_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"(?:youtu\.be/|/shorts/|v=)([A-Za-z0-9_-]{6,})", url)
    return m.group(1) if m else None


class YouTubeStudioAdapter(PlatformAdapter):
    """Adapter for YouTube Shorts uploads via YouTube Studio Chrome CDP."""

    def __init__(self, port: int | None = None):
        cfg = settings.load()
        browser_cfg = cfg.get("browser", {})
        self._port = port or int(browser_cfg.get("port", 9444) if isinstance(browser_cfg, dict) else 9444)
        self._cfg = (cfg.get("platforms") or {}).get("youtube_studio") or {}

    @property
    def platform_name(self) -> str:
        return "youtube_studio"

    @property
    def capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            max_characters=5000,
            supports_markdown=False,
            supports_images=False,
            max_images=0,
            supports_video=True,
            max_video_size_mb=512,
            supported_video_extensions=(".mp4", ".mov", ".m4v", ".webm"),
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
        page = await self._open_stealth(YT_STUDIO_URL)
        try:
            await browser.settle_page(page, 4.0)
            for _ in range(16):
                try:
                    data = json.loads(await page.eval(CHECK_SESSION_JS) or "{}")
                    if data.get("logged_in"):
                        ch = data.get("channel") or self._cfg.get("channel_name") or "youtube_channel"
                        return {"ok": True, "platform": "youtube_studio", "handle": ch, "error": None}
                except (CDPError, OSError, asyncio.TimeoutError, ValueError):
                    pass
                await asyncio.sleep(0.5)
            return {
                "ok": False,
                "platform": "youtube_studio",
                "handle": None,
                "error": "Not logged in to YouTube Studio in automation browser",
            }
        finally:
            await page.__aexit__(None, None, None)

    def check_session(self) -> dict[str, Any]:
        try:
            return asyncio.run(self._async_check_session())
        except Exception as exc:
            return {"ok": False, "platform": "youtube_studio", "handle": None, "error": str(exc)}

    async def _async_publish(self, payload: PublishPayload) -> PublishResult:
        video_candidates = payload.video_paths()
        if not video_candidates:
            raise MediaContractError(
                "YouTube Studio payload has no video file path",
                platform="youtube_studio",
                stage="media_contract",
            )
        video_path = Path(video_candidates[0])
        if not video_path.exists():
            raise MediaContractError(
                f"YouTube Studio video file does not exist: {video_path}",
                platform="youtube_studio",
                stage="media_contract",
            )
        if video_path.suffix.lower() not in VIDEO_EXTENSIONS:
            raise MediaContractError(
                f"Unsupported YouTube Studio video format: {video_path.suffix}",
                platform="youtube_studio",
                stage="media_contract",
            )

        browser.ensure_chrome()
        page = await self._open_stealth(YT_STUDIO_URL)
        try:
            await browser.settle_page(page, 4.0)

            # 1. Open Create -> Upload videos picker
            picker_ready = False
            for _ in range(12):
                res = json.loads(await page.eval(OPEN_UPLOAD_DIALOG_JS) or "{}")
                if res.get("status") == "picker_open":
                    picker_ready = True
                    break
                if res.get("status") == "clicked_create":
                    if res.get("coords"):
                        await browser.human_move_and_click(page, res["coords"]["x"], res["coords"]["y"])
                    await asyncio.sleep(0.8)
                    menu_res = await page.eval(CLICK_UPLOAD_MENU_JS)
                    if menu_res == "clicked_upload":
                        picker_ready = True
                        break
                await asyncio.sleep(0.6)

            if not picker_ready:
                arts = await capture_failure_artifacts(page, "youtube_studio")
                raise ComposerOpenError(
                    "Could not open YouTube Studio upload dialog",
                    platform="youtube_studio",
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
                    for sel in ('ytcp-uploads-file-picker input[type="file"]', 'input[type="file"]'):
                        inp = await page.send("DOM.querySelector", nodeId=root_id, selector=sel)
                        if inp.get("nodeId"):
                            await page.send("DOM.setFileInputFiles", files=[file_arg], nodeId=inp["nodeId"])
                            attached = True
                            break
                if attached:
                    break
                await asyncio.sleep(0.6)

            if not attached:
                arts = await capture_failure_artifacts(page, "youtube_studio")
                raise MediaContractError(
                    "YouTube Studio file input not found",
                    platform="youtube_studio",
                    stage="media_attach",
                    artifacts=arts,
                )

            # 3. Wait for Details dialog & populate Title + Description + Made for kids
            details_ok = False
            video_url: str | None = None
            for _ in range(30):
                await asyncio.sleep(1.0)
                st = json.loads(await page.eval(DETAILS_READY_JS) or "{}")
                if st.get("ready"):
                    details_ok = True
                    video_url = st.get("video_url") or video_url
                    break

            if not details_ok:
                arts = await capture_failure_artifacts(page, "youtube_studio")
                raise SelectorError(
                    "YouTube Studio upload details dialog did not load",
                    platform="youtube_studio",
                    stage="details_open",
                    artifacts=arts,
                )

            meta = payload.extra_metadata or {}
            title = str(meta.get("title") or video_path.stem).strip()[:100]
            if "#shorts" not in title.lower() and len(title) <= 92:
                title = f"{title} #Shorts"
            desc = payload.text[: self.capabilities.max_characters]
            made_for_kids = bool(self._cfg.get("made_for_kids", False))

            fill_js = (
                FILL_DETAILS_JS.replace("__TITLE_TEXT__", json.dumps(title))
                .replace("__DESC_TEXT__", json.dumps(desc))
                .replace("__MADE_FOR_KIDS__", json.dumps(made_for_kids))
            )
            fill_res = json.loads(await page.eval(fill_js) or "{}")
            if fill_res.get("error"):
                arts = await capture_failure_artifacts(page, "youtube_studio")
                raise SelectorError(
                    f"YouTube Studio fill error: {fill_res['error']}",
                    platform="youtube_studio",
                    stage="fill_details",
                    artifacts=arts,
                )
            # Fallback to CDP Input.insertText if Polymer ignored synthetic DOM text updates
            for box_idx, val, key in ((0, title, "title_len"), (1, desc, "desc_len")):
                if val and fill_res.get(key, 1) == 0:
                    await page.eval(
                        f"(() => {{ const b = document.querySelectorAll('ytcp-uploads-dialog #textbox')[{box_idx}]; if (b) {{ b.focus(); document.execCommand('selectAll', false, null); }} }})()"
                    )
                    await page.send("Input.insertText", text=val)
                    await asyncio.sleep(0.2)
            video_url = fill_res.get("video_url") or video_url

            # 4. Advance Next x3 (Video elements -> Checks -> Visibility)
            for step_idx in range(3):
                step_done = False
                for _ in range(15):
                    nxt = await page.eval(CLICK_NEXT_JS)
                    if nxt == "clicked":
                        step_done = True
                        break
                    await asyncio.sleep(0.8)
                if not step_done:
                    arts = await capture_failure_artifacts(page, "youtube_studio")
                    raise SelectorError(
                        f"YouTube Studio Next button blocked at step {step_idx + 1}",
                        platform="youtube_studio",
                        stage=f"next_{step_idx + 1}",
                        artifacts=arts,
                    )
                await asyncio.sleep(0.8)

            # 5. Select Visibility & wait for upload to finish before clicking Done/Publish
            vis = str(self._cfg.get("visibility") or "public").strip().upper()
            if vis not in ("PUBLIC", "UNLISTED", "PRIVATE"):
                vis = "PUBLIC"

            clicked_done = False
            vis_js = SET_VISIBILITY_AND_DONE_JS.replace("__VIS_NAME__", json.dumps(vis))
            for _ in range(120):
                res = json.loads(await page.eval(vis_js) or "{}")
                video_url = res.get("video_url") or video_url
                if res.get("clicked_done"):
                    clicked_done = True
                    break
                await asyncio.sleep(1.0)

            if not clicked_done:
                arts = await capture_failure_artifacts(page, "youtube_studio")
                raise SelectorError(
                    "YouTube Studio Publish/Done button never became ready",
                    platform="youtube_studio",
                    stage="submit",
                    artifacts=arts,
                )

            # 6. Confirm publish modal
            confirmed = False
            for _ in range(30):
                await asyncio.sleep(1.0)
                conf = json.loads(await page.eval(PUBLISH_CONFIRMED_JS) or "{}")
                video_url = conf.get("video_url") or video_url
                if conf.get("done"):
                    confirmed = True
                    break

            return PublishResult(
                platform="youtube_studio",
                success=True,
                post_id=_yt_id_from_url(video_url),
                url=video_url,
                verified=confirmed,
                raw_response={"submitted": True, "visibility": vis, "video_url": video_url},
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
                platform="youtube_studio",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except AdapterError as exc:
            return PublishResult(
                platform="youtube_studio",
                success=False,
                error=str(exc),
                artifacts=dict(getattr(exc, "artifacts", {}) or {}),
            )
        except (CDPError, OSError, asyncio.TimeoutError) as exc:
            return PublishResult(platform="youtube_studio", success=False, error=f"{type(exc).__name__}: {exc}")

    def verify(self, post_id: str | None, text_snippet: str) -> bool:
        if not post_id:
            return False
        async def _check() -> bool:
            page = await self._open_stealth(f"https://www.youtube.com/watch?v={post_id}")
            try:
                await browser.settle_page(page, 3.0)
                title = str(await page.eval("document.title") or "")
                return "unavailable" not in title.lower() and bool(title.strip())
            finally:
                await page.__aexit__(None, None, None)

        try:
            return asyncio.run(_check())
        except Exception:
            return False
