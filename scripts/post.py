#!/usr/bin/env python
"""Post text, images, or .mp4 videos to X through a logged-in browser CDP session.

Every post is verified by reading the profile back.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    from scripts import browser, ledger, settings, validator
    from scripts.browser import CDPError, Session
    from scripts.validator import (
        GuardRailError,
        HandleMismatchError,
        validate_draft_guardrails,
    )
except ImportError:
    import browser
    import ledger
    import settings
    import validator
    from browser import CDPError, Session
    from validator import (
        GuardRailError,
        HandleMismatchError,
        validate_draft_guardrails,
    )

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state.json"
SHOTS = ROOT / "shots"

DIALOG = '[role="dialog"]'
EDITOR = '[data-testid="tweetTextarea_0"]'
POST_BTN = '[data-testid="tweetButton"]'
FILE_INPUT = 'input[type="file"][data-testid="fileInput"]'

ATTACH_POLLS = 30
ATTACH_POLL_INTERVAL = 1.0
VIDEO_ATTACH_POLLS = 150
VIDEO_ATTACH_POLL_INTERVAL = 1.0


def load_state() -> dict:
    return ledger.load_state(STATE)


def _record_post(entry: dict, kind: str, match: dict | None, day: int | None) -> None:
    if kind == "ai_update" and not match:
        entry["note"] = "NOT counted - verification failed"
    with ledger.state_transaction(STATE) as fresh:
        fresh.setdefault("posts", []).append(entry)
        if kind == "ai_update" and match and day is not None:
            fresh["ai_update_day"] = day
            fresh["last_ai_update"] = entry["at"]


def next_day(st: dict | None = None) -> int:
    st = st or load_state()
    return int(st.get("ai_update_day", 0)) + 1


def cfg() -> dict:
    return settings.load()


def handle() -> str:
    c = cfg()
    x_handle = (c.get("platforms") or {}).get("x", {}).get("handle") or c.get("handle") or ""
    return str(x_handle).strip().lstrip("@")


def max_chars() -> int:
    return settings.limit(cfg())["chars"]


LOGIN_JS = r"""
(() => {
  const url = location.href;
  const btn = document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]');
  const raw = btn ? (btn.innerText || '') : '';
  const m = raw.match(/@([A-Za-z0-9_]{1,20})/);
  const prof = document.querySelector('a[data-testid="AppTabBar_Profile_Link"]');
  const ph = prof ? (prof.getAttribute('href') || '').replace(/^\//, '') : null;
  let h = (m ? m[1] : ph) || null;
  if (!h) {
    const profLink = Array.from(document.querySelectorAll('nav a[href], header a[href], a[href]'))
      .map(a => a.getAttribute('href') || '')
      .find(href => href.match(/^\/[A-Za-z0-9_]{1,20}$/) && !['/home', '/explore', '/notifications', '/messages', '/i', '/settings', '/search', '/compose'].includes(href.toLowerCase()));
    if (profLink) {
      h = profLink.replace(/^\//, '');
    }
  }
  const login_form = !!document.querySelector('input[name="text"], input[autocomplete="username"]');
  return JSON.stringify({url, handle: h, logged_in: !!h, login_form,
                         raw: raw.replace(/\n/g, ' ').slice(0, 120)});
})()
"""


async def wait_login(page: Session, timeout: float = 25.0) -> dict:
    deadline = time.time() + timeout
    info: dict = {}
    while time.time() < deadline:
        try:
            info = json.loads(await page.eval(LOGIN_JS) or "{}")
        except (CDPError, OSError, asyncio.TimeoutError):
            info = {}
        if info.get("handle") or info.get("login_form"):
            return info
        await asyncio.sleep(1.0)
    return info


async def _open(url: str) -> Session:
    ws = await browser.open_page(url)
    sess = Session(ws)
    page = await sess.__aenter__()
    await page.send("Page.enable")
    await page.send("Runtime.enable")
    return page


async def session_info() -> dict:
    browser.ensure_chrome()
    page = await _open("https://x.com/home")
    try:
        await browser.settle_page(page, 4)
        return await wait_login(page)
    finally:
        await page.__aexit__(None, None, None)


def require_session(expect: str | None = None) -> dict:
    info = asyncio.run(session_info())
    expect = (expect if expect is not None else handle()).lower()
    if not info.get("logged_in") or not info.get("handle"):
        raise SystemExit(json.dumps({
            "error": "not logged in",
            "fix": "sign in to x.com in the automation browser window, then re-run",
            **info}, indent=2))
    if expect and info["handle"].lower() != expect:
        raise HandleMismatchError(
            f"WRONG ACCOUNT: expected @{expect}, found @{info['handle']}. Refusing to post."
        )
    return info


FOCUS_JS = r"""
(() => {
  const root = document.querySelector('[role="dialog"]');
  if (!root) return 'no-editor';
  const el = root.querySelector('[data-testid="tweetTextarea_0"]');
  if (!el) return 'no-editor';
  el.focus();
  try {
    const r = document.createRange();
    r.selectNodeContents(el);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
  } catch (e) {}
  return 'focused:' + (document.activeElement === el);
})()
"""

COMPOSE_READY_JS = r"""
(() => {
  const root = document.querySelector('[role="dialog"]');
  if (!root) return 'no-dialog';
  return root.querySelector('[data-testid="tweetTextarea_0"]') ? 'ready' : 'no-editor';
})()
"""

COMPOSE_STATE_JS = r"""
(() => {
  const root = document.querySelector('[role="dialog"]');
  const btn = root ? (root.querySelector('[data-testid="tweetButton"]')
    || root.querySelector('button[data-testid*="tweetButton"]')
    || root.querySelector('div[role="button"][data-testid*="tweetButton"]')) : null;
  const ed  = root ? root.querySelector('[data-testid="tweetTextarea_0"]') : null;
  const toast = document.querySelector('[data-testid="toast"]');
  const txt = document.body ? document.body.innerText : '';
  const imgs = root
    ? [...root.querySelectorAll('[data-testid="attachments"] img, img[src^="blob:"]')]
    : [];
  const videos = root
    ? [...root.querySelectorAll('[data-testid="attachments"] video, [data-testid="videoPlayer"] video, video')]
    : [];
  const attachEl = root ? root.querySelector('[data-testid="attachments"]') : null;
  const attachText = attachEl ? (attachEl.innerText || '') : '';
  const pctMatch = attachText.match(/(\d{1,3})%/);
  const progressPct = pctMatch ? parseInt(pctMatch[1], 10) : null;
  const videoUploading = (
    (progressPct !== null && progressPct < 100)
    || /\b(uploading|processing)\b/i.test(attachText)
  );
  const previews = (() => {
    if (!root) return 0;
    const tagged = root.querySelectorAll('[data-testid="attachedImage"]').length;
    return tagged || imgs.length;
  })();
  const decoded = imgs.filter(i => i.naturalWidth > 0).length;
  const btnDisabled = btn ? (btn.getAttribute('aria-disabled') === 'true' || !!btn.disabled) : null;
  return JSON.stringify({
    has_editor: !!ed,
    editor_text: ed ? (ed.innerText || '') : '',
    btn_found: !!btn,
    btn_disabled: btnDisabled,
    media_count: previews,
    video_count: videos.length,
    video_uploading: videoUploading,
    uploading: imgs.length > 0 && decoded < imgs.length,
    toast: toast ? (toast.innerText || '').replace(/\n/g,' ').slice(0,160) : null,
    modal_open: !!document.querySelector('[aria-labelledby="modal-header"]'),
    sent: /Your post was sent/i.test(txt),
    error: (((toast ? toast.innerText : '') + ' ' + (document.querySelector('[aria-labelledby="modal-header"]')?.innerText || '')).match(/(Something went wrong|Whoops|Try again|exceeded|too long|unable to process|file is too large)[^\n]{0,90}/i)||[''])[0].trim(),
    url: location.href,
  });
})()
"""


async def _insert_text(page: Session, text: str) -> str:
    state = await page.eval(FOCUS_JS)
    if state != "focused:true":
        await asyncio.sleep(0.4)
        await page.eval(FOCUS_JS)
    await page.send("Input.insertText", text=text)
    await asyncio.sleep(0.8)
    return json.loads(await page.eval(COMPOSE_STATE_JS)).get("editor_text", "")


async def _attach_images(page: Session, paths: list[Path]) -> str:
    files = [browser.browser_file_path(path) for path in paths]
    if not files:
        return "no-files"
    doc = await page.send("DOM.getDocument", depth=-1)
    node = await page.send(
        "DOM.querySelector", nodeId=doc["root"]["nodeId"], selector=f"{DIALOG} {FILE_INPUT}"
    )
    if not node.get("nodeId"):
        return "no-file-input"
    await page.send("DOM.setFileInputFiles", files=files, nodeId=node["nodeId"])
    seen = 0
    for _ in range(ATTACH_POLLS):
        await asyncio.sleep(ATTACH_POLL_INTERVAL)
        st = json.loads(await page.eval(COMPOSE_STATE_JS))
        seen = int(st.get("media_count") or 0)
        if seen >= len(files) and not st.get("uploading"):
            return f"attached:{seen}"
    if seen >= len(files):
        return "fail:uploading"
    return f"fail:partial:{seen}/{len(files)}"


async def _attach_video(page: Session, path: Path) -> str:
    """Attach an .mp4/.mov video in X's compose dialog and wait for upload readiness."""
    file_arg = browser.browser_file_path(path)
    doc = await page.send("DOM.getDocument", depth=-1)
    root_id = doc["root"]["nodeId"]
    node = await page.send("DOM.querySelector", nodeId=root_id, selector=f"{DIALOG} {FILE_INPUT}")
    if not node.get("nodeId"):
        node = await page.send("DOM.querySelector", nodeId=root_id, selector=f'{DIALOG} input[type="file"]')
    if not node.get("nodeId"):
        return "no-file-input"

    await page.send("DOM.setFileInputFiles", files=[file_arg], nodeId=node["nodeId"])
    seen_videos = 0
    for _ in range(VIDEO_ATTACH_POLLS):
        await asyncio.sleep(VIDEO_ATTACH_POLL_INTERVAL)
        st = json.loads(await page.eval(COMPOSE_STATE_JS))
        if st.get("error"):
            return f"fail:error:{st['error']}"
        seen_videos = int(st.get("video_count") or 0)
        uploading = bool(st.get("video_uploading"))
        btn_ready = st.get("btn_disabled") is False
        if seen_videos >= 1 and not uploading and btn_ready:
            return "attached:video:1"
    if seen_videos >= 1:
        return "fail:video_uploading_timeout"
    return "fail:no_video_preview"


async def _attach_image(page: Session, path: Path) -> str:
    return await _attach_images(page, [path])


async def _click_post(page: Session) -> str:
    for _ in range(25):
        await asyncio.sleep(0.5)
        st = json.loads(await page.eval(COMPOSE_STATE_JS))
        if st.get("btn_disabled") is False:
            pos_js = """
            (() => {
                const root = document.querySelector('[role="dialog"]');
                if (!root) return null;
                const btn = root.querySelector('[data-testid="tweetButton"]')
                    || root.querySelector('button[data-testid*="tweetButton"]')
                    || root.querySelector('div[role="button"][data-testid*="tweetButton"]');
                if (!btn) return null;
                const r = btn.getBoundingClientRect();
                return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
            })()
            """
            pos = await page.eval(pos_js)
            if not (pos and isinstance(pos, dict)):
                return "no-dialog"
            await page.send("Input.dispatchMouseEvent", type="mouseMoved", x=pos["x"], y=pos["y"])
            await page.send("Input.dispatchMouseEvent", type="mousePressed", x=pos["x"], y=pos["y"], button="left", clickCount=1)
            await asyncio.sleep(0.1)
            await page.send("Input.dispatchMouseEvent", type="mouseReleased", x=pos["x"], y=pos["y"], button="left", clickCount=1)
            await page.eval("(() => { const root = document.querySelector('[role=\"dialog\"]'); if (!root) return; const b = root.querySelector('[data-testid=\"tweetButton\"]') || root.querySelector('button[data-testid*=\"tweetButton\"]') || root.querySelector('div[role=\"button\"][data-testid*=\"tweetButton\"]'); if (b) b.click(); })()")
            return "clicked"

    return "button never enabled"


PROFILE_JS = r"""
(() => {
  const out = [...document.querySelectorAll('article[data-testid="tweet"]')]
    .slice(0, %d).map(a => {
      const t = a.querySelector('[data-testid="tweetText"]');
      const link = a.querySelector('a[href*="/status/"]');
      const time = a.querySelector('time');
      return {text: t ? t.innerText : '',
              url: link ? 'https://x.com' + link.getAttribute('href') : '',
              at: time ? time.getAttribute('datetime') : ''};
    });
  return JSON.stringify(out);
})()
"""


async def _read_profile(h: str | None = None, limit: int = 4,
                        wait: float = 30.0, target: str | None = None,
                        interval: float = 2.0) -> list[dict]:
    h = h or handle()
    page = await _open(f"https://x.com/{h}")
    try:
        await browser.settle_page(page, 6)
        deadline = time.time() + wait
        rows: list[dict] = []
        attempts = 0
        while time.time() < deadline:
            rows = json.loads(await page.eval(PROFILE_JS % limit) or "[]")
            if rows and (not target or any(target in _norm(r.get("text")) for r in rows)):
                return rows
            attempts += 1
            if attempts % 3 == 0:
                await page.send("Page.reload", ignoreCache=True)
                await browser.settle_page(page, 4)
            await asyncio.sleep(interval)
        return rows
    finally:
        await page.__aexit__(None, None, None)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


SCROLL_TO_ARTICLE_JS = r"""
(() => {
  const el = document.querySelector('article[data-testid="tweet"]');
  if (!el) return 'no-article';
  el.scrollIntoView({block: 'start'});
  window.scrollBy(0, -110);
  return 'scrolled:' + (el.querySelector('[data-testid="tweetText"]') ? 'with-text' : 'no-text');
})()
"""


async def capture(what: str = "profile", h: str | None = None) -> dict:
    h = h or handle()
    url = f"https://x.com/{h}" if what == "profile" else "https://x.com/compose/post"
    SHOTS.mkdir(parents=True, exist_ok=True)
    path = SHOTS / f"{what}.png"
    page = await _open(url)
    try:
        await browser.settle_page(page, 4.0 if what == "profile" else 3.0)
        await page.send("Emulation.setDeviceMetricsOverride", width=1280, height=1000,
                        deviceScaleFactor=1, mobile=False)
        note = None
        if what == "profile":
            note = await page.eval(SCROLL_TO_ARTICLE_JS)
            await asyncio.sleep(1.0)
        res = await page.send("Page.captureScreenshot", format="png")
        path.write_bytes(base64.b64decode(res["data"]))
        title = await page.eval("document.title")
    finally:
        await page.__aexit__(None, None, None)
    return {"screenshot": str(path.resolve()), "what": what, "url": url,
            "title": title, "framing": note}


async def do_post(text: str, image: Path | None = None, kind: str = "value",
                  dry_run: bool = False, settle: float = 4.0,
                  images: list[Path] | None = None,
                  video: Path | None = None) -> dict:
    c = cfg()
    st = load_state()
    media_paths = [Path(path) for path in (images or [])]
    if image is not None and Path(image) not in media_paths:
        media_paths.insert(0, Path(image))
    day = next_day(st) if kind == "ai_update" else None
    header = None
    if kind == "ai_update" and c.get("ai_update_enabled", True):
        header = (c.get("ai_update_header") or "Daily AI updates | Day {day}").replace("{day}", str(day))
    body = f"{header}\n\n{text}" if header else text

    is_video = video is not None or kind == "video"
    validate_draft_guardrails(
        draft={"text": body, "kind": kind},
        cfg=c,
        state=st,
        platform="x",
        raise_on_error=True,
        check_warmup=not dry_run and not is_video,
        check_measured=not is_video,
        video_mode=is_video,
    )

    browser.ensure_chrome()
    page = await _open("https://x.com/compose/post")
    try:
        await browser.settle_page(page, settle)
        info = await wait_login(page)
        if not info.get("logged_in"):
            return {"error": "session expired mid-flow", "logged_in": False, **info}
        if handle() and info.get("handle", "").lower() != handle().lower():
            raise HandleMismatchError(
                f"WRONG ACCOUNT: expected @{handle()}, found @{info.get('handle')}. Refusing to post."
            )

        ready = "no-dialog"
        for _ in range(20):
            ready = await page.eval(COMPOSE_READY_JS)
            if ready == "ready":
                break
            await asyncio.sleep(0.5)
        if ready != "ready":
            return {"error": f"X compose dialog not ready: {ready}",
                    "url": await page.eval("location.href")}

        got = await _insert_text(page, body)
        probe = body.strip()[:20]
        if probe and probe not in got:
            return {"error": "text did not land in the composer", "editor": got[:200]}

        media_status = None
        if video is not None:
            media_status = await _attach_video(page, Path(video))
        elif media_paths:
            media_status = await _attach_images(page, media_paths)

        SHOTS.mkdir(parents=True, exist_ok=True)
        shot = SHOTS / "compose.png"
        shotdata = await page.send("Page.captureScreenshot", format="png")
        shot.write_bytes(base64.b64decode(shotdata["data"]))

        if (video is not None or media_paths) and not str(media_status or "").startswith("attached:"):
            return {"error": f"media attach failed: {media_status}",
                    "media": media_status, "screenshot": str(shot)}

        if dry_run:
            return {"dry_run": True, "chars": len(body), "editor_text": got[:200],
                    "screenshot": str(shot), "media": media_status, "next_day": day,
                    "note": "nothing was published"}

        click = await _click_post(page)
        if click != "clicked":
            return {"error": f"Post button click failed: {click}", "click": click, "screenshot": str(shot)}
        sent = False
        wait_checks = 60 if video is not None else 30
        for _ in range(wait_checks):
            await asyncio.sleep(1.0)
            cs = json.loads(await page.eval(COMPOSE_STATE_JS))
            if cs.get("sent") or (not cs.get("modal_open") and not cs.get("has_editor")):
                sent = True
                break
            if cs.get("error"):
                return {"error": cs["error"], "click": click, "screenshot": str(shot)}
    finally:
        await page.__aexit__(None, None, None)

    active_handle = handle() or str(info.get("handle") or "").strip().lstrip("@")
    head = _norm(body)[:60]
    match = None
    feed: list[dict] = []
    try:
        feed = await _read_profile(h=active_handle, wait=90.0, target=head[:40])
    except (CDPError, OSError, asyncio.TimeoutError) as err:
        print(f"  ! read-back failed: {err}", file=sys.stderr)
    match = next((p for p in feed if head and head[:40] in _norm(p.get("text"))), None)

    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "kind": kind, "day": day,
        "slot": datetime.now().strftime("%H:%M"),
        "text": body, "media": media_status,
        "tweet_url": (match or {}).get("url"),
        "verified": bool(match),
        "toast_sent": sent,
        "screenshot": str(shot),
    }
    _record_post(entry, kind, match, day)

    shot_profile = None
    try:
        shot_profile = (await capture("profile", h=active_handle))["screenshot"]
    except (CDPError, OSError, asyncio.TimeoutError) as err:
        print(f"  ! profile screenshot failed: {err}", file=sys.stderr)

    return {"posted": bool(match), "verified": bool(match), "day": day,
            "tweet_url": entry["tweet_url"], "toast_sent": sent,
            "screenshot": str(shot), "profile_screenshot": shot_profile,
            "profile_head": feed[:1]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="status",
                    choices=["check", "post", "compose", "verify", "status", "shot"])
    ap.add_argument("--text", default=None)
    ap.add_argument("--text-file", default=None)
    ap.add_argument("--image", default=None)
    ap.add_argument("--video", default=None)
    ap.add_argument("--kind", default="video", choices=["video", "value", "ai_update"])
    ap.add_argument("--what", default="profile", choices=["profile", "compose"])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if a.cmd == "status":
        st = load_state()
        print(json.dumps({"handle": handle() or "(not set)",
                          "max_chars": max_chars(),
                          "posts": len(st.get("posts", [])),
                          "videos": len(st.get("videos", []))}, indent=2))
        return
    if a.cmd == "check":
        info = require_session()
        print(json.dumps({**info, "max_chars": max_chars(), "ok": True}, indent=2))
        return
    if a.cmd == "verify":
        print(json.dumps(asyncio.run(_read_profile()), indent=2, ensure_ascii=False)[:2000])
        return
    if a.cmd == "shot":
        print(json.dumps(asyncio.run(capture(a.what)), indent=2))
        return

    text = a.text
    if a.text_file:
        text = Path(a.text_file).read_text(encoding="utf-8")
    if not text:
        raise SystemExit("need --text or --text-file")
    require_session()
    out = asyncio.run(do_post(
        text,
        image=Path(a.image) if a.image else None,
        video=Path(a.video) if a.video else None,
        kind=a.kind,
        dry_run=a.dry_run,
    ))
    print(json.dumps(out, indent=2, ensure_ascii=False)[:2500])


if __name__ == "__main__":
    main()
