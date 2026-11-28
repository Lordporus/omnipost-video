#!/usr/bin/env python
"""1-Command Smart Browser Launcher for OmniPost Video (Local + VPS HTTPS Portal).

Automatically detects the runtime environment:
  - Local Windows / macOS: Opens visible Chrome on CDP port 9444 with 5 login tabs.
  - Linux VPS / Docker: Ensures Xvfb + Chromium CDP, opens 5 login tabs, and starts
    the 30-min password-protected noVNC + cloudflared HTTPS portal.

CLI:
  python scripts/open_browser.py            # Open browser (visible local or VPS HTTPS portal)
  python scripts/open_browser.py --check    # Verify all 5 sessions & snapshot profile backup
  python scripts/open_browser.py --stop     # Stop VPS HTTPS tunnel without closing Chrome
  python scripts/open_browser.py --status   # Show active VPS portal status
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import browser, login_portal, login_setup, profile_backup, settings
except ImportError:
    import browser  # type: ignore[no-redef]
    import login_portal  # type: ignore[no-redef]
    import login_setup  # type: ignore[no-redef]
    import profile_backup  # type: ignore[no-redef]
    import settings  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def is_vps_environment() -> bool:
    """Return True when running inside Docker or a Linux/Xvfb VPS environment."""
    return (
        os.environ.get("IS_DOCKER") == "1"
        or os.environ.get("IS_LINUX") == "1"
        or sys.platform.startswith("linux")
    )


def launch_smart_browser(
    *,
    minutes: int = 30,
    notify: bool = False,
    no_tunnel: bool = False,
    force_mode: str | None = None,
) -> dict[str, Any]:
    """Launch either the VPS HTTPS portal or local visible CDP Chrome."""
    vps = (force_mode == "vps") if force_mode else is_vps_environment()
    if force_mode == "local":
        vps = False

    if vps:
        portal = login_portal.start_portal(
            minutes=minutes,
            open_tabs=True,
            use_tunnel=not no_tunnel,
            notify_telegram=notify,
        )
        return {"mode": "vps_https_portal", **portal}

    c = settings.load()
    enabled = settings.get_enabled_video_platforms(c)
    urls = [login_setup.CDP_LOGIN_URLS[p] for p in enabled if p in login_setup.CDP_LOGIN_URLS]
    if urls:
        browser.ensure_chrome(url=urls[0], force_visible=True)
        import asyncio
        asyncio.run(browser.open_tabs(urls))
    return {
        "mode": "local_desktop",
        "cdp_port": browser._port(),
        "window_visible": browser._has_visible_chrome_window(),
        "profile_dir": str(settings.profile_dir(c)),
        "opened_login_tabs": urls,
        "next": "Complete logins in Chrome, then run: omnipost browser check",
    }


def check_and_backup() -> dict[str, Any]:
    """Run readiness checks and snapshot the profile if all CDP sessions are healthy."""
    checks = login_setup.check_all_integrations(save_handles=True)
    platforms = checks.get("platforms") or {}
    all_ok = bool(platforms) and all(bool(v.get("ok")) for v in platforms.values())
    if all_ok:
        backup_res = profile_backup.backup_profile()
    else:
        backup_res = {"ok": False, "reason": "some_sessions_not_logged_in"}
    return {"checks": checks, "profile_backup": backup_res}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="Verify all 5 sessions and snapshot profile backup")
    ap.add_argument("--stop", action="store_true", help="Stop VPS HTTPS tunnel (keeps Chrome & cookies intact)")
    ap.add_argument("--status", action="store_true", help="Show active VPS portal status")
    ap.add_argument("--ttl", type=int, default=30, help="VPS HTTPS portal expiry in minutes (default: 30)")
    ap.add_argument("--notify", action="store_true", help="Send VPS HTTPS portal URL & password to Telegram")
    ap.add_argument("--no-tunnel", action="store_true", help="On VPS, bind 127.0.0.1:6080 only without cloudflared")
    ap.add_argument("--mode", choices=["local", "vps"], default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.stop:
        print(json.dumps(login_portal.stop_portal(), indent=2))
        return 0
    if args.status:
        print(json.dumps(login_portal.status_portal(), indent=2))
        return 0
    if args.check:
        report = check_and_backup()
        print(json.dumps(report, indent=2))
        platforms = (report.get("checks") or {}).get("platforms") or {}
        return 0 if all(bool(v.get("ok")) for v in platforms.values()) else 1

    res = launch_smart_browser(
        minutes=args.ttl,
        notify=args.notify,
        no_tunnel=args.no_tunnel,
        force_mode=args.mode,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
