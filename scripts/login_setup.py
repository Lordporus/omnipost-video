#!/usr/bin/env python
"""One-Command Login Bootstrapper & Session Readiness Checker for OmniPost Video.

Opens all enabled CDP login tabs inside the automation Chrome window (visible in
noVNC on port 6080 on VPS) so the client can complete one-time logins, and
checks live readiness across all 6 platforms + Google Drive + Telegram.

CLI:
  python scripts/login_setup.py                # Open 5 CDP login tabs in browser
  python scripts/login_setup.py --check          # Verify all active platform sessions & Drive
  python scripts/login_setup.py --test-telegram  # Send a test alert to Telegram
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import browser, settings, validator
except ImportError:
    import browser  # type: ignore[no-redef]
    import settings  # type: ignore[no-redef]
    import validator  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CDP_LOGIN_URLS: dict[str, str] = {
    "x": "https://x.com/i/flow/login",
    "threads": "https://www.threads.net/login",
    "instagram": "https://www.instagram.com/accounts/login/",
    "youtube_studio": "https://studio.youtube.com/",
    "facebook": "https://www.facebook.com/",
    "dailymotion": "https://www.dailymotion.com/partner",
}


def open_login_tabs(cfg: dict[str, Any] | None = None) -> list[str]:
    """Ensure browser is running and open login tabs for all enabled CDP platforms."""
    c = cfg or settings.load()
    enabled = settings.get_enabled_video_platforms(c)
    urls = [CDP_LOGIN_URLS[p] for p in enabled if p in CDP_LOGIN_URLS]
    if not urls:
        return []
    browser.ensure_chrome(url=urls[0])
    asyncio.run(browser.open_tabs(urls))
    return urls


def _save_detected_handles(platforms_report: dict[str, Any]) -> list[str]:
    """Persist auto-detected handles into config.json when currently blank."""
    if not settings.CONFIG_PATH.exists():
        return []
    try:
        raw_cfg = json.loads(settings.CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []

    plat_cfg = raw_cfg.setdefault("platforms", {})
    updated: list[str] = []
    generic = {"logged_in_user", "personal_profile", "youtube_channel", ""}

    for key, field_name in (
        ("x", "handle"),
        ("threads", "handle"),
        ("instagram", "handle"),
        ("youtube_studio", "channel_name"),
    ):
        res = platforms_report.get(key) or {}
        detected = str(res.get("handle") or "").strip().lstrip("@")
        if res.get("ok") and detected and detected.lower() not in generic:
            entry = plat_cfg.setdefault(key, {})
            if not str(entry.get(field_name) or "").strip():
                entry[field_name] = detected
                updated.append(f"{key}.{field_name}={detected}")

    if updated:
        settings.CONFIG_PATH.write_text(
            json.dumps(raw_cfg, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return updated


def check_all_integrations(
    cfg: dict[str, Any] | None = None,
    test_telegram: bool = False,
    save_handles: bool = True,
) -> dict[str, Any]:
    """Check session/credential readiness for all 6 platforms, Drive, and optionally Telegram."""
    c = cfg or settings.load()
    report: dict[str, Any] = {"platforms": {}, "google_drive": {}, "telegram": {}}

    for adapter in settings.get_active_adapters(c):
        name = adapter.platform_name.lower()
        try:
            report["platforms"][name] = adapter.check_session()
        except Exception as exc:
            report["platforms"][name] = {"ok": False, "platform": name, "error": str(exc)}

    if save_handles:
        saved = _save_detected_handles(report["platforms"])
        if saved:
            report["saved_handles"] = saved

    gcfg = ((c.get("watcher") or {}).get("google_drive") or {})
    if gcfg.get("enabled", False):
        cred_raw = str(gcfg.get("credentials_file") or "")
        cred_path = settings.resolve_path(cred_raw) if cred_raw else None
        folder_id = str(gcfg.get("folder_id") or "").strip()
        ok = bool(cred_path and cred_path.exists() and folder_id and folder_id != "YOUR_GOOGLE_DRIVE_FOLDER_ID")
        report["google_drive"] = {
            "enabled": True,
            "ok": ok,
            "credentials_exists": bool(cred_path and cred_path.exists()),
            "folder_id_set": bool(folder_id and folder_id != "YOUR_GOOGLE_DRIVE_FOLDER_ID"),
        }
    else:
        report["google_drive"] = {"enabled": False, "ok": True}

    if test_telegram:
        from scripts import notify_webhook
        creds = notify_webhook._load_webhook_credentials()
        tg = creds.get("telegram")
        if tg:
            ok, msg = validator.validate_webhook("telegram", tg["token"], tg["chat_id"])
            report["telegram"] = {"ok": ok, "detail": msg}
        else:
            report["telegram"] = {"ok": False, "detail": "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set"}

    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="Verify active sessions, Dailymotion API, and Drive")
    ap.add_argument("--test-telegram", action="store_true", help="Send a test ping to configured Telegram chat")
    ap.add_argument("--no-open", action="store_true", help="Skip opening browser login tabs")
    args = ap.parse_args(argv)

    cfg = settings.load()
    out: dict[str, Any] = {}

    if not args.no_open and not args.check:
        opened = open_login_tabs(cfg)
        out["opened_login_tabs"] = opened
        out["hint"] = "Complete logins inside Chrome (or via noVNC on port 6080), then run: python scripts/login_setup.py --check"

    if args.check or args.test_telegram:
        out["checks"] = check_all_integrations(cfg, test_telegram=args.test_telegram)

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
