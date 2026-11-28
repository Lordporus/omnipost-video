#!/usr/bin/env python
"""Minimal Chrome DevTools Protocol driver for OmniPost Video.

Talks straight to a Chrome/Chromium debugging port, against a dedicated profile
directory that only this tool uses. No browser-automation framework, no
Playwright, no Selenium - one dependency (`websockets`).

CLI:
  python browser.py info      # is Chrome up, which tabs are open
  python browser.py launch    # start the automation browser
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

try:
    from scripts import settings
except ImportError:
    import settings  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class CDPError(RuntimeError):
    pass


def _browser_config() -> dict:
    return settings.load().get("browser") or {}


def _port() -> int:
    return int(_browser_config().get("port") or 9444)


def _host_raw() -> str:
    return (os.environ.get("BROWSER_HOST")
            or _browser_config().get("host")
            or "127.0.0.1").strip()


def _host() -> str:
    """Resolve the CDP host."""
    raw = _host_raw()
    if raw.lower() in ("localhost", "127.0.0.1", "::1"):
        return "127.0.0.1"
    try:
        ipaddress.ip_address(raw)
        return raw
    except ValueError:
        try:
            return socket.gethostbyname(raw)
        except OSError:
            return raw


def _is_remote() -> bool:
    return _host() not in ("127.0.0.1", "::1")


def _base() -> str:
    return f"http://{_host()}:{_port()}"


def _rewrite_ws(url: str) -> str:
    if not _is_remote():
        return url
    host = _host()
    for local in ("127.0.0.1", "localhost"):
        url = url.replace(f"//{local}:", f"//{host}:")
    return url


def http_json(path: str, timeout: float = 5) -> Any:
    with urllib.request.urlopen(f"{_base()}{path}", timeout=timeout) as resp:
        return json.load(resp)


def browser_ws() -> str:
    return _rewrite_ws(http_json("/json/version")["webSocketDebuggerUrl"])


def list_tabs() -> list[dict]:
    tabs = [t for t in http_json("/json/list") if t.get("type") == "page"]
    for tab in tabs:
        if tab.get("webSocketDebuggerUrl"):
            tab["webSocketDebuggerUrl"] = _rewrite_ws(tab["webSocketDebuggerUrl"])
    return tabs


def alive() -> bool:
    try:
        http_json("/json/version", timeout=3)
        return True
    except Exception:
        return False


def _has_visible_chrome_window(port: int | None = None) -> bool:
    """Return True if a Chrome/Edge window for our CDP profile is visible on Windows."""
    if not sys.platform.startswith("win"):
        return True
    p = port or _port()
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                (
                    f"Get-CimInstance Win32_Process -Filter \"name = 'chrome.exe'\" "
                    f"| Where-Object {{ $_.CommandLine -like '*--remote-debugging-port={p}*' }} "
                    f"| ForEach-Object {{ (Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue).MainWindowHandle }}"
                ),
            ],
            text=True,
            timeout=15,
            stderr=subprocess.DEVNULL,
        )
        return any(line.strip().isdigit() and int(line.strip()) != 0 for line in out.splitlines())
    except Exception:
        return False


def _spawn_visible_windows(chrome: Path, args: list[str]) -> bool:
    """Launch Chrome on the user's interactive Windows desktop via Task Scheduler (/IT)."""
    import tempfile

    arg_str = subprocess.list2cmdline(args).replace('"', '""')
    chrome_str = str(chrome).replace('"', '""')
    vbs = Path(tempfile.gettempdir()) / "omnipost_launch_chrome.vbs"
    vbs.write_text(
        f'CreateObject("WScript.Shell").Run """{chrome_str}"" {arg_str}", 1, False\n',
        encoding="utf-8",
    )

    task_name = "OmniPostChrome"
    try:
        subprocess.run(
            [
                "schtasks",
                "/Create",
                "/TN",
                task_name,
                "/SC",
                "ONCE",
                "/ST",
                "23:59",
                "/TR",
                f'wscript.exe "{vbs}"',
                "/F",
                "/IT",
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
        subprocess.run(
            ["schtasks", "/Run", "/TN", task_name],
            capture_output=True,
            timeout=10,
            check=True,
        )
        subprocess.run(
            ["schtasks", "/Delete", "/TN", task_name, "/F"],
            capture_output=True,
            timeout=10,
        )
        return True
    except Exception:
        try:
            subprocess.Popen(["explorer.exe", str(vbs)])
            return True
        except Exception:
            try:
                import ctypes
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "open", str(chrome), subprocess.list2cmdline(args), None, 1
                )
                return int(rc) > 32
            except Exception:
                return False


def ensure_chrome(wait: float = 25, url: str = "https://x.com/home", *, force_visible: bool = False) -> bool:
    """Return True if the debug port answers, launching the browser if needed."""
    if alive():
        if force_visible and sys.platform.startswith("win") and not _has_visible_chrome_window():
            graceful_close(timeout=3.0)
            if alive():
                try:
                    subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-Command",
                            (
                                f"Get-CimInstance Win32_Process -Filter \"name = 'chrome.exe'\" "
                                f"| Where-Object {{ $_.CommandLine -like '*--remote-debugging-port={_port()}*' }} "
                                f"| ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
                            ),
                        ],
                        capture_output=True,
                        timeout=5,
                    )
                    time.sleep(0.5)
                except Exception:
                    pass
        else:
            return True
    if _is_remote():
        raise CDPError(
            f"remote browser at {_base()} is not reachable; "
            "start Chrome/Edge with --remote-debugging-port and check BROWSER_HOST")
    cfg = settings.load()
    bcfg = cfg.get("browser") or {}
    chrome = settings.find_chrome(bcfg.get("chrome_path") or "")
    if not chrome:
        raise CDPError(
            "No Chrome/Chromium/Edge found. Install one, or set "
            "browser.chrome_path in config.json to the executable.")
    prof = settings.profile_dir(cfg)
    for lock in prof.glob("Singleton*"):
        try:
            lock.unlink()
        except OSError:
            pass

    flags = [
        str(chrome),
        f"--remote-debugging-port={_port()}",
        "--remote-allow-origins=*",
        f"--user-data-dir={prof}",
        "--new-window",
        "--window-size=1280,800",
        "--window-position=50,50",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
        url,
    ]
    if bcfg.get("headless") or os.environ.get("HEADLESS") == "1":
        flags.append("--headless=new")

    is_container_or_linux = (
        sys.platform.startswith("linux")
        or os.environ.get("IS_DOCKER") == "1"
    )
    if is_container_or_linux:
        for flag in ("--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--password-store=basic"):
            if flag not in flags:
                flags.append(flag)
    kwargs: dict[str, Any] = {"stdout": subprocess.DEVNULL,
                              "stderr": subprocess.DEVNULL,
                              "stdin": subprocess.DEVNULL}
    if sys.platform.startswith("win"):
        is_headless = bool(bcfg.get("headless") or os.environ.get("HEADLESS") == "1")
        if is_headless:
            kwargs["creationflags"] = 0x00000008 | 0x00000200
            kwargs["close_fds"] = True
            subprocess.Popen(flags, **kwargs)
        elif not _spawn_visible_windows(Path(chrome), flags[1:]):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 1  # SW_SHOWNORMAL
            kwargs["startupinfo"] = si
            kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
            kwargs["close_fds"] = True
            subprocess.Popen(flags, **kwargs)
    else:
        kwargs["start_new_session"] = True
        subprocess.Popen(flags, **kwargs)
    deadline = time.time() + wait
    while time.time() < deadline:
        if alive():
            time.sleep(2.0)
            cleanup_ephemeral_tabs()
            return True
        time.sleep(0.5)
    raise CDPError(f"browser did not open port {_port()} within {wait}s")


def graceful_close(timeout: float = 5.0) -> bool:
    """Gracefully close the CDP browser so SQLite Cookies and Local Storage flush cleanly."""
    if not alive():
        return True
    try:
        async def _close() -> None:
            ws = browser_ws()
            async with Session(ws) as s:
                await s.send("Browser.close")
        asyncio.run(_close())
    except Exception:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not alive():
            return True
        time.sleep(0.2)
    return not alive()


def browser_file_path(path: str | Path) -> str:
    """Return a path the browser process can open."""
    raw = Path(path)
    try:
        resolved = raw.resolve()
    except OSError:
        resolved = raw
    if not _is_remote():
        return str(resolved)
    host_root = (os.environ.get("BROWSER_HOST_PROJECT_ROOT")
                 or _browser_config().get("host_project_root") or "").strip()
    if not host_root:
        return str(resolved)
    prefix = "/app/"
    for candidate in (raw.as_posix(), resolved.as_posix()):
        if candidate.startswith(prefix):
            return host_root.rstrip("/\\") + "/" + candidate[len(prefix):]
    return str(resolved)


class Session:
    """One CDP websocket connection (page or browser scope)."""

    def __init__(self, ws_url: str):
        self.ws_url = ws_url
        self._id = 0

    async def __aenter__(self) -> "Session":
        import websockets
        self.ws = await websockets.connect(self.ws_url, max_size=256 * 1024 * 1024,
                                           ping_interval=None)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.ws.close()

    async def send(self, method: str, **params) -> dict:
        self._id += 1
        mid = self._id
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=60)
            msg = json.loads(raw)
            if msg.get("method") == "Page.javascriptDialogOpening":
                self._id += 1
                await self.ws.send(
                    json.dumps({
                        "id": self._id,
                        "method": "Page.handleJavaScriptDialog",
                        "params": {"accept": True},
                    })
                )
                continue
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def eval(self, expression: str, await_promise: bool = False) -> Any:
        res = await self.send("Runtime.evaluate", expression=expression,
                              awaitPromise=await_promise, returnByValue=True)
        if "exceptionDetails" in res:
            raise CDPError(f"JS error: {res['exceptionDetails'].get('text')} "
                           f"{res['exceptionDetails'].get('exception', {}).get('description','')}")
        return res.get("result", {}).get("value")

    async def wait_ready(self, timeout: float = 30) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if await self.eval("document.readyState") == "complete":
                    return
            except (CDPError, OSError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(0.5)

    async def goto(self, url: str, settle: float = 4.0) -> None:
        await self.send("Page.navigate", url=url)
        await self.wait_ready()
        await asyncio.sleep(settle)


async def open_page(url: str = "about:blank") -> str:
    """Find existing tab with matching domain or create a new one pointing at `url`."""
    if url and url != "about:blank":
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        domain = parsed.netloc.replace("www.", "").lower()
        if domain:
            for tab in list_tabs():
                tab_url = tab.get("url", "").lower()
                tab_parsed = urllib.parse.urlparse(tab_url)
                tab_domain = tab_parsed.netloc.replace("www.", "").lower()
                is_threads = ("threads.com" in domain or "threads.net" in domain) and ("threads.com" in tab_domain or "threads.net" in tab_domain)
                if tab_domain == domain or tab_domain.endswith("." + domain) or is_threads:
                    ws = tab["webSocketDebuggerUrl"]
                    clean_tab = tab_url.split("?")[0].rstrip("/").lower()
                    clean_target = url.split("?")[0].rstrip("/").lower()
                    needs_nav = False
                    if is_threads:
                        target_norm = clean_target.replace("threads.net", "threads.com")
                        tab_norm = clean_tab.replace("threads.net", "threads.com")
                        needs_nav = target_norm != tab_norm
                    elif clean_target not in clean_tab:
                        needs_nav = True

                    try:
                        async with Session(ws) as p:
                            await p.send("Page.bringToFront")
                            if needs_nav:
                                await p.send("Page.navigate", url=url)
                    except Exception:
                        pass
                    return ws

    async with Session(browser_ws()) as browser:
        target = await browser.send("Target.createTarget", url=url)
        tid = target["targetId"]
    for _ in range(40):
        for tab in list_tabs():
            if tab["id"] == tid:
                return tab["webSocketDebuggerUrl"]
        await asyncio.sleep(0.3)
    raise CDPError("new tab never appeared in /json/list")


async def settle_page(page: "Session", settle: float, timeout: float = 40) -> None:
    """Wait for load as best we can; never let navigation kill the run."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if await page.eval("document.readyState") == "complete":
                break
        except (CDPError, OSError, asyncio.TimeoutError):
            pass
        await asyncio.sleep(0.4)
    await asyncio.sleep(settle)


def close_tab(tab_id_or_ws: str) -> bool:
    """Closes a tab by its targetId or webSocketDebuggerUrl."""
    if not isinstance(tab_id_or_ws, str) or not tab_id_or_ws:
        return False
    tab_id = tab_id_or_ws.rstrip("/").split("/")[-1]
    try:
        with urllib.request.urlopen(f"{_base()}/json/close/{tab_id}", timeout=5):
            return True
    except Exception:
        return False


def close_tabs_matching(substr: str) -> int:
    n = 0
    for tab in list_tabs():
        if substr in (tab.get("url") or ""):
            if close_tab(tab.get("id") or ""):
                n += 1
    return n


# ------------------------------------------------------------------ OS/X11 Cursor & Human Pacing

def bezier_points(
    start: tuple[int, int],
    end: tuple[int, int],
    steps: int = 16,
    rng: random.Random | None = None,
) -> list[tuple[int, int]]:
    """Generate a smooth cubic Bezier cursor trajectory with subtle human arc."""
    steps = max(2, int(steps))
    rand = rng or random
    x0, y0 = float(start[0]), float(start[1])
    x3, y3 = float(end[0]), float(end[1])
    dx, dy = x3 - x0, y3 - y0
    spread = max(12.0, min(140.0, (abs(dx) + abs(dy)) * 0.2))

    cx1 = x0 + dx * 0.3 + rand.uniform(-spread, spread)
    cy1 = y0 + dy * 0.3 + rand.uniform(-spread, spread)
    cx2 = x0 + dx * 0.7 + rand.uniform(-spread, spread)
    cy2 = y0 + dy * 0.7 + rand.uniform(-spread, spread)

    pts: list[tuple[int, int]] = []
    for i in range(1, steps + 1):
        t = i / steps
        inv = 1.0 - t
        bx = (inv ** 3) * x0 + 3 * (inv ** 2) * t * cx1 + 3 * inv * (t ** 2) * cx2 + (t ** 3) * x3
        by = (inv ** 3) * y0 + 3 * (inv ** 2) * t * cy1 + 3 * inv * (t ** 2) * cy2 + (t ** 3) * y3
        if i < steps:
            bx += rand.uniform(-1.5, 1.5)
            by += rand.uniform(-1.5, 1.5)
        pts.append((max(0, int(round(bx))), max(0, int(round(by)))))
    return pts


def move_os_cursor(x: int, y: int) -> bool:
    """Move the OS/X11 pointer without injecting anything into Chrome's DOM."""
    if _is_remote():
        return False
    try:
        if sys.platform.startswith("linux"):
            xdotool = shutil.which("xdotool")
            if not xdotool:
                return False
            subprocess.run(
                [xdotool, "mousemove", "--sync", str(int(x)), str(int(y))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                check=False,
            )
            return True
        if sys.platform == "win32":
            import ctypes
            return bool(ctypes.windll.user32.SetCursorPos(int(x), int(y)))
    except Exception:
        return False
    return False


async def human_move_and_click(
    page: "Session",
    x: int,
    y: int,
    *,
    start: tuple[int, int] | None = None,
    cursor_overlay: bool | None = None,
    human_pacing: bool | None = None,
) -> None:
    """Move cursor along a Bezier trajectory (syncing OS pointer if enabled) and click."""
    bcfg = _browser_config()
    use_os_cursor = bool(bcfg.get("cursor_overlay", True)) if cursor_overlay is None else cursor_overlay
    use_pacing = bool(bcfg.get("human_pacing", True)) if human_pacing is None else human_pacing

    origin = start or (
        max(10, int(x) - random.randint(90, 220)),
        max(10, int(y) - random.randint(60, 180)),
    )
    steps = random.randint(10, 18) if use_pacing else 2
    for px, py in bezier_points(origin, (int(x), int(y)), steps=steps):
        if use_os_cursor:
            move_os_cursor(px, py)
        try:
            await page.send("Input.dispatchMouseEvent", type="mouseMoved", x=px, y=py)
        except Exception:
            pass
        if use_pacing:
            await asyncio.sleep(random.uniform(0.01, 0.025))

    if use_pacing:
        await asyncio.sleep(random.uniform(0.04, 0.1))
    await page.send(
        "Input.dispatchMouseEvent",
        type="mousePressed",
        x=int(x),
        y=int(y),
        button="left",
        clickCount=1,
    )
    if use_pacing:
        await asyncio.sleep(random.uniform(0.05, 0.12))
    await page.send(
        "Input.dispatchMouseEvent",
        type="mouseReleased",
        x=int(x),
        y=int(y),
        button="left",
        clickCount=1,
    )


async def human_type(page: "Session", text: str, *, human_pacing: bool | None = None) -> None:
    """Insert text via CDP Input.insertText with natural chunked cadence."""
    bcfg = _browser_config()
    use_pacing = bool(bcfg.get("human_pacing", True)) if human_pacing is None else human_pacing
    if not use_pacing or len(text) <= 24:
        await page.send("Input.insertText", text=text)
        return

    idx = 0
    while idx < len(text):
        chunk_len = random.randint(8, 22)
        chunk = text[idx : idx + chunk_len]
        await page.send("Input.insertText", text=chunk)
        idx += chunk_len
        if idx < len(text):
            await asyncio.sleep(random.uniform(0.03, 0.09))


async def open_tabs(urls: list[str]) -> list[str]:
    """Open multiple URLs in the automation browser (reusing matching domain tabs)."""
    opened: list[str] = []
    for url in urls:
        opened.append(await open_page(url))
    return opened


def cleanup_ephemeral_tabs() -> int:
    """Closes all orphan rendering and preview tabs without killing the browser."""
    try:
        tabs = list_tabs()
        if len(tabs) <= 1:
            return 0
    except Exception:
        return 0
    count = 0
    for pattern in ("data:text/html", "preview.html"):
        count += close_tabs_matching(pattern)
    return count


def screenshot(url: str, out: str, settle: float = 5.0,
               full_page: bool = True) -> dict:
    """Save a PNG screenshot of ``url``."""
    import base64

    async def _shot() -> dict:
        ws = await open_page(url)
        async with Session(ws) as page:
            await page.send("Page.enable")
            await page.send("Runtime.enable")
            await settle_page(page, settle)
            res = await page.send("Page.captureScreenshot", format="png",
                                  captureBeyondViewport=full_page)
            meta = await page.eval("JSON.stringify({url:location.href,title:document.title})")
        return {"png": base64.b64decode(res["data"]), "meta": json.loads(meta or "{}")}

    ensure_chrome()
    got = asyncio.run(_shot())
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(got["png"])
    return {"screenshot": str(path.resolve()), **got["meta"]}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "info"
    if cmd == "info":
        print(json.dumps({
            "alive": alive(),
            "host": _host(),
            "remote": _is_remote(),
            "port": _port(),
            "profile_dir": str(settings.profile_dir()),
            "chrome": str(settings.find_chrome(
                (settings.load().get("browser") or {}).get("chrome_path") or "") or "NOT FOUND"),
            "tabs": [{"title": t.get("title"), "url": (t.get("url") or "")[:90]}
                     for t in (list_tabs() if alive() else [])],
        }, indent=2))
    elif cmd == "launch":
        print(json.dumps({"started": ensure_chrome(), "port": _port()}))
    else:
        raise SystemExit(__doc__)
