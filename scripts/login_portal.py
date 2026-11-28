#!/usr/bin/env python
"""On-Demand Password-Protected noVNC + Cloudflare Quick Tunnel Login Portal.

Keeps noVNC OFF by default 24/7. When the Fiverr client needs to perform their
one-time 5-account browser login, run:

  python scripts/login_portal.py start    # Launches password-protected noVNC + 30m HTTPS tunnel
  python scripts/login_portal.py status   # Shows active portal URL & expiry
  python scripts/login_portal.py stop     # Tears down tunnel, websockify, and x11vnc
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import string
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import login_setup
except ImportError:
    import login_setup  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PORTAL_STATE_PATH = ROOT / ".login_portal.json"
TUNNEL_LOG_PATH = ROOT / "shots" / "login_portal_tunnel.log"
TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)


def generate_vnc_password(length: int = 12) -> str:
    """Generate a URL/VNC-safe random password."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(max(8, int(length))))


def _is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_pid(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
            deadline = time.time() + 2.0
            while time.time() < deadline and _is_pid_alive(pid):
                time.sleep(0.1)
            if _is_pid_alive(pid):
                os.kill(pid, signal.SIGKILL)
        return True
    except OSError:
        return False


def _spawn_detached(cmd: list[str], *, log_file: Path | None = None, env: dict[str, str] | None = None) -> int:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "env": env or os.environ.copy(),
    }
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = open(log_file, "w", encoding="utf-8")
        kwargs["stdout"] = fh
        kwargs["stderr"] = subprocess.STDOUT
    else:
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL

    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
        kwargs["close_fds"] = True
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kwargs)
    if log_file is not None:
        fh.close()
    return int(proc.pid)


def _wait_for_tunnel_url(log_path: Path, timeout: float = 20.0) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log_path.exists():
            try:
                content = log_path.read_text(encoding="utf-8", errors="replace")
                m = TRYCLOUDFLARE_RE.search(content)
                if m:
                    return m.group(0)
            except OSError:
                pass
        time.sleep(0.5)
    return None


def stop_portal(state_path: Path | None = None) -> dict[str, Any]:
    """Stop all running login portal processes and clear the state file."""
    target = state_path or PORTAL_STATE_PATH
    if not target.exists():
        return {"stopped": True, "was_active": False, "killed_pids": []}

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        data = {}

    killed: list[int] = []
    pids = data.get("pids") or {}
    for role in ("watchdog", "cloudflared", "websockify", "x11vnc"):
        pid = pids.get(role)
        if isinstance(pid, int) and _is_pid_alive(pid):
            if _kill_pid(pid):
                killed.append(pid)

    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    return {"stopped": True, "was_active": True, "killed_pids": killed}


def status_portal(state_path: Path | None = None) -> dict[str, Any]:
    """Return current login portal status and live PIDs."""
    target = state_path or PORTAL_STATE_PATH
    if not target.exists():
        return {"active": False}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {"active": False, "error": "corrupt portal state file"}

    pids = data.get("pids") or {}
    alive = {role: _is_pid_alive(pid) for role, pid in pids.items() if isinstance(pid, int)}
    return {
        "active": any(alive.values()),
        "https_url": data.get("https_url"),
        "local_url": data.get("local_url"),
        "expires_at": data.get("expires_at"),
        "alive": alive,
    }


def start_portal(
    *,
    minutes: int = 30,
    open_tabs: bool = True,
    use_tunnel: bool = True,
    notify_telegram: bool = False,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Start password-protected noVNC (127.0.0.1:6080) + Cloudflare Quick Tunnel."""
    target = state_path or PORTAL_STATE_PATH
    stop_portal(state_path=target)

    novnc_port = int(os.environ.get("NOVNC_PORT") or 6080)
    vnc_port = int(os.environ.get("VNC_PORT") or 5900)
    display = os.environ.get("DISPLAY") or ":99"
    password = (os.environ.get("VNC_PASSWORD") or "").strip() or generate_vnc_password()

    pids: dict[str, int] = {}
    warnings: list[str] = []

    if open_tabs:
        try:
            login_setup.open_login_tabs()
        except Exception as exc:
            warnings.append(f"Could not open CDP login tabs automatically: {exc}")

    env = os.environ.copy()
    env["DISPLAY"] = display

    x11vnc_bin = shutil.which("x11vnc")
    websockify_bin = shutil.which("websockify")
    fluxbox_bin = shutil.which("fluxbox")

    if x11vnc_bin and websockify_bin:
        if fluxbox_bin:
            _spawn_detached([fluxbox_bin], env=env)
        pids["x11vnc"] = _spawn_detached(
            [
                x11vnc_bin,
                "-display",
                display,
                "-forever",
                "-shared",
                "-rfbport",
                str(vnc_port),
                "-passwd",
                password,
                "-localhost",
            ],
            env=env,
        )
        pids["websockify"] = _spawn_detached(
            [
                websockify_bin,
                "--web=/usr/share/novnc/",
                f"127.0.0.1:{novnc_port}",
                f"127.0.0.1:{vnc_port}",
            ],
            env=env,
        )
    else:
        warnings.append("x11vnc or websockify not installed on this host (expected inside Linux VPS/Docker).")

    https_url: str | None = None
    if use_tunnel:
        cloudflared_bin = shutil.which("cloudflared")
        if cloudflared_bin:
            pids["cloudflared"] = _spawn_detached(
                [
                    cloudflared_bin,
                    "tunnel",
                    "--no-autoupdate",
                    "--url",
                    f"http://127.0.0.1:{novnc_port}",
                ],
                log_file=TUNNEL_LOG_PATH,
                env=env,
            )
            found = _wait_for_tunnel_url(TUNNEL_LOG_PATH, timeout=20.0)
            if found:
                https_url = f"{found}/vnc.html"
            else:
                warnings.append("cloudflared started, but trycloudflare.com URL did not appear within 20s.")
        else:
            warnings.append("cloudflared not installed; use SSH tunnel to 127.0.0.1:6080.")

    ttl_seconds = max(60, int(minutes) * 60)
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()
    pids["watchdog"] = _spawn_detached(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "_watchdog",
            "--ttl",
            str(ttl_seconds),
            "--state-file",
            str(target),
        ],
        env=env,
    )

    state_doc = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": expires_at,
        "expires_in_minutes": int(minutes),
        "local_url": f"http://127.0.0.1:{novnc_port}/vnc.html",
        "https_url": https_url,
        "vnc_password": password,
        "pids": pids,
        "warnings": warnings,
    }
    target.write_text(json.dumps(state_doc, indent=2), encoding="utf-8")

    if notify_telegram:
        try:
            from scripts import notify_webhook
            portal_link = https_url or state_doc["local_url"]
            notify_webhook.dispatch_webhook(
                event="login_portal",
                title="OmniPost Video Login Portal Ready",
                message=(
                    f"URL: {portal_link}\n"
                    f"VNC Password: {password}\n"
                    f"Expires in: {int(minutes)}m ({expires_at})"
                ),
            )
        except Exception as exc:
            warnings.append(f"Telegram notify failed: {exc}")

    return state_doc


def _run_watchdog(ttl_seconds: int, state_path: Path) -> int:
    time.sleep(max(1, ttl_seconds))
    stop_portal(state_path=state_path)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["start", "stop", "status", "_watchdog"])
    ap.add_argument("--minutes", type=int, default=30, help="Auto-timeout in minutes (default: 30)")
    ap.add_argument("--no-tabs", action="store_true", help="Do not auto-open the 5 CDP login tabs")
    ap.add_argument("--no-tunnel", action="store_true", help="Bind 127.0.0.1:6080 only without cloudflared")
    ap.add_argument("--notify", action="store_true", help="Send portal URL and password to Telegram")
    ap.add_argument("--ttl", type=int, default=1800, help=argparse.SUPPRESS)
    ap.add_argument("--state-file", default=str(PORTAL_STATE_PATH), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    state_file = Path(args.state_file)
    if args.cmd == "_watchdog":
        return _run_watchdog(args.ttl, state_file)
    if args.cmd == "stop":
        print(json.dumps(stop_portal(state_path=state_file), indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(status_portal(state_path=state_file), indent=2))
        return 0

    res = start_portal(
        minutes=args.minutes,
        open_tabs=not args.no_tabs,
        use_tunnel=not args.no_tunnel,
        notify_telegram=args.notify,
        state_path=state_file,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
