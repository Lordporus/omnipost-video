#!/usr/bin/env python
"""Readiness check for OmniPost Video.

Verifies Python version, dependencies, config, Chrome/Chromium availability,
watcher directories, and optionally live browser CDP sessions.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import settings
except ImportError:
    import settings  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

OK, WARN, BAD = "OK", "WARN", "MISSING"


def check_python() -> tuple[str, str]:
    if sys.version_info < (3, 10):
        return BAD, f"python {sys.version.split()[0]} - needs 3.10+"
    return OK, f"python {sys.version.split()[0]}"


def check_deps() -> tuple[str, str]:
    missing = []
    for mod in ("websockets", "requests"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        return BAD, f"missing {', '.join(missing)} - run: pip install -r requirements.txt"
    return OK, "websockets & requests installed"


def check_config() -> tuple[str, str]:
    if not settings.CONFIG_PATH.exists():
        if os.environ.get("CI") and settings.EXAMPLE_PATH.exists():
            return OK, f"CI environment active ({settings.EXAMPLE_PATH.name} present)"
        return BAD, f"no config.json - run: cp {settings.EXAMPLE_PATH.name} config.json"
    c = settings.load()
    active = settings.get_enabled_video_platforms(c)
    if not active:
        return WARN, "config.json ok, but no video platforms enabled"
    return OK, f"config.json ok - enabled: {', '.join(active)}"


def check_chrome() -> tuple[str, str]:
    cfg = settings.load()
    explicit = (cfg.get("browser") or {}).get("chrome_path") or ""
    found = settings.find_chrome(explicit)
    if not found:
        return BAD, "no Chrome/Chromium/Edge found - install one or set browser.chrome_path"
    return OK, str(found)


def check_dirs() -> tuple[str, str]:
    cfg = settings.load()
    state_path = settings.resolve_path(cfg.get("state_path") or "./state.json")
    env_path = ROOT / ".env"
    for bad_dir in (state_path, env_path):
        if bad_dir.exists() and bad_dir.is_dir():
            return BAD, f"{bad_dir.name} is a directory (Docker bind-mount issue) - remove dir and create file"
    wcfg = cfg.get("watcher") or {}
    local_dir = settings.resolve_path(wcfg.get("local_dir") or "./incoming_videos")
    archive_dir = settings.resolve_path(wcfg.get("archive_dir") or "./archived_videos")
    shots_dir = ROOT / "shots"
    for p in (local_dir, archive_dir, shots_dir):
        p.mkdir(parents=True, exist_ok=True)
    return OK, f"writable: {local_dir.name}, {archive_dir.name}, shots"


def check_live() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    try:
        import browser
        if not browser.alive():
            browser.ensure_chrome()
        out.append((OK, f"automation browser up on port {browser._port()}"))
    except Exception as err:
        out.append((WARN, f"browser not running: {str(err)[:80]}"))
        return out

    for adapter in settings.get_active_adapters():
        try:
            sess = adapter.check_session()
            if sess.get("ok"):
                h = sess.get("handle") or "logged in"
                out.append((OK, f"{adapter.platform_name.upper()} session live ({h})"))
            else:
                out.append((WARN, f"{adapter.platform_name.upper()} session not ready: {sess.get('error', 'not logged in')}"))
        except Exception as err:
            out.append((WARN, f"could not check {adapter.platform_name}: {str(err)[:80]}"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="also test browser and platform sessions")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--healthcheck", action="store_true", help="exit 1 if any check is MISSING")
    a = ap.parse_args(argv)

    results = [
        ("python", check_python()),
        ("dependencies", check_deps()),
        ("config", check_config()),
        ("chrome", check_chrome()),
        ("directories", check_dirs()),
    ]
    if a.live:
        results += [("live", r) for r in check_live()]

    if a.json:
        print(json.dumps([{"check": k, "status": s, "detail": d} for k, (s, d) in results], indent=2))
    else:
        for k, (s, d) in results:
            print(f"[{s:7}] {k:14} {d}")

    blocked = sum(1 for _, (s, _) in results if s == BAD)
    if a.healthcheck:
        return 1 if blocked else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
