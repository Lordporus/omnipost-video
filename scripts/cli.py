#!/usr/bin/env python
"""OmniPost Video — Unified Open-Source CLI (`omnipost`).

Supports both:
  1. Interactive persistent shell (`omnipost` with no args -> `omnipost> ` REPL)
  2. Direct 1-line subcommands (`omnipost browser open`, `omnipost run --now`, etc.)
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BANNER = r"""
   ___                  _ ____           _    __     ___     _
  / _ \ _ __ ___  _ __ (_)  _ \ ___  ___| |_  \ \   / (_) __| | ___  ___
 | | | | '_ ` _ \| '_ \| | |_) / _ \/ __| __|  \ \ / /| |/ _` |/ _ \/ _ \
 | |_| | | | | | | | | | |  __/ (_) \__ \ |_    \ V / | | (_| |  __/ (_) |
  \___/|_| |_| |_|_| |_|_|_|   \___/|___/\__|    \_/  |_|\__,_|\___|\___/
"""

TOP_HELP = """\
Setup & Health:
  [1] doctor               Check Python, deps, config, Chrome, and dirs
                           [Processes: none (read-only diagnostics)]
  [2] status               Show queued, in-progress, and completed videos
                           [Processes: none (reads state.json)]
  [3] schedule             Show today's 3x/day jittered posting slots
                           [Processes: none (reads/writes drafts/*.json)]

Browser & Sessions:
  [4] browser open         Open visible Chrome (local) or 30m HTTPS portal (VPS)
                           [Processes: Local=chrome.exe :9444 | VPS=Xvfb, chromium, x11vnc, websockify, cloudflared]
  [5] browser check        Verify all 5 logins & snapshot cookie backup
                           [Processes: connects to CDP :9444, writes chrome-profile.backup/]
      browser backup       Snapshot Cookies & Local Storage to backup dir
      browser restore      Restore Cookies & Local Storage from backup
      browser close        Gracefully flush cookies & close CDP browser
      portal start         Start 30m password-protected VPS HTTPS login portal
      portal status        Show active VPS HTTPS portal URL & expiry
      portal stop          Stop VPS HTTPS tunnel (keeps Chrome & cookies running)

Video Pipeline:
  [6] scan                 Sync Google Drive Batch Drop & enqueue new .mp4s
                           [Processes: Drive API sync + updates state.json]
  [7] run --now            Run one immediate publish across enabled platforms
                           [Processes: publish_worker.py subprocesses + CDP :9444]
  [8] watch                Start 24/7 watcher daemon (Drive, 3x/day, 24h keepalive)
                           [Processes: continuous video_watcher daemon + publish_worker.py]
  [9] help / [0] exit      Show commands or exit interactive shell
"""

SHORTCUT_MAP: dict[str, list[str]] = {
    "1": ["doctor"],
    "2": ["status"],
    "3": ["schedule"],
    "4": ["browser", "open"],
    "5": ["browser", "check"],
    "6": ["scan"],
    "7": ["run", "--now"],
    "8": ["watch"],
    "9": ["help"],
}


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="omnipost",
        description="OmniPost Video — 6-Platform Affiliate Video Syndication Engine",
        epilog=TOP_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="command", metavar="<command>")

    # Setup & Health
    p_doc = sub.add_parser(
        "doctor",
        help="Check Python, deps, config, Chrome, and dirs [Processes: none]",
        description="Checks environment readiness. Processes launched: none (read-only).",
    )
    p_doc.add_argument("--live", action="store_true", help="Also probe live CDP Chrome sessions")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output")

    sub.add_parser(
        "status",
        help="Show queued, in-progress, and completed videos [Processes: none]",
        description="Displays ledger queue summary. Processes launched: none (reads state.json).",
    )

    p_sched = sub.add_parser(
        "schedule",
        help="Show today's 3x/day jittered slots [Processes: none]",
        description="Shows or generates today's 3x/day schedule. Processes launched: none.",
    )
    p_sched.add_argument("--date", default=None, help="Target date YYYY-MM-DD")

    # Browser & Sessions
    p_browser = sub.add_parser(
        "browser",
        help="Manage CDP browser, logins, and cookie backups",
        description=(
            "Browser & session management.\n"
            "  open    -> Launches visible chrome.exe :9444 (local) or Xvfb+chromium+noVNC+cloudflared (VPS)\n"
            "  check   -> Connects to CDP :9444, verifies 5 logins, snapshots chrome-profile.backup/\n"
            "  backup  -> Copies Cookies & Local Storage to backup dir\n"
            "  restore -> Restores Cookies & Local Storage from backup dir\n"
            "  close   -> Sends CDP Browser.close to flush cookies cleanly"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    b_sub = p_browser.add_subparsers(dest="browser_action", metavar="<action>", required=True)
    b_open = b_sub.add_parser("open", help="Open visible Chrome (local) or 30m HTTPS portal (VPS)")
    b_open.add_argument("--ttl", type=int, default=30, help="VPS portal expiry in minutes (default: 30)")
    b_open.add_argument("--notify", action="store_true", help="Send VPS portal link & password to Telegram")
    b_open.add_argument("--no-tunnel", action="store_true", help="On VPS, bind 127.0.0.1:6080 without cloudflared")
    b_sub.add_parser("check", help="Verify all 5 logins & snapshot cookie backup")
    b_sub.add_parser("backup", help="Snapshot Cookies & Local Storage backup")
    b_sub.add_parser("restore", help="Restore Cookies & Local Storage from backup")
    b_sub.add_parser("close", help="Gracefully flush cookies & close CDP browser")

    # Portal
    p_portal = sub.add_parser(
        "portal",
        help="Control 30m VPS HTTPS noVNC login portal [Processes: x11vnc, websockify, cloudflared]",
        description=(
            "Controls the temporary VPS HTTPS login portal.\n"
            "  start  -> Launches x11vnc, websockify, cloudflared, and 30m _watchdog\n"
            "  status -> Reads .login_portal.json\n"
            "  stop   -> Stops tunnel/VNC processes (keeps Chrome & cookies running)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pt_sub = p_portal.add_subparsers(dest="portal_action", metavar="<action>", required=True)
    pt_start = pt_sub.add_parser("start", help="Start 30m HTTPS login portal")
    pt_start.add_argument("--minutes", type=int, default=30, help="Auto-timeout minutes (default: 30)")
    pt_start.add_argument("--notify", action="store_true", help="Send portal link & password to Telegram")
    pt_start.add_argument("--no-tunnel", action="store_true", help="Bind 127.0.0.1:6080 only")
    pt_sub.add_parser("status", help="Show active portal URL & expiry")
    pt_sub.add_parser("stop", help="Stop portal processes (keeps Chrome & cookies)")

    # Video Pipeline
    sub.add_parser(
        "scan",
        help="Sync Google Drive & enqueue new .mp4s [Processes: Drive API + state.json]",
        description="Syncs Google Drive Batch Drop and scans incoming_videos/. Processes: Drive API.",
    )

    p_run = sub.add_parser(
        "run",
        help="Run one scheduled slot (or --now) [Processes: publish_worker + CDP :9444]",
        description="Runs one publish cycle. Processes launched: per-platform publish_worker.py + CDP :9444.",
    )
    p_run.add_argument("--now", action="store_true", help="Publish next queued video immediately")
    p_run.add_argument("--dry-run", action="store_true", help="Evaluate without posting or moving files")

    p_watch = sub.add_parser(
        "watch",
        help="Start 24/7 watcher daemon [Processes: video_watcher + publish_worker]",
        description="Continuous daemon for Drive sync, 3x/day slots, 24h keepalive & archive pruning.",
    )
    p_watch.add_argument("--interval", type=int, default=0, help="Override poll interval seconds")
    p_watch.add_argument("--dry-run", action="store_true", help="Evaluate without posting or moving files")

    return ap


def _live_status_line() -> str:
    try:
        from scripts import browser, ledger, open_browser, settings

        env_label = "VPS/Linux" if open_browser.is_vps_environment() else "Local Desktop"
        cdp_state = "UP" if browser.alive() else "OFF"
        cfg = settings.load()
        plats = settings.get_enabled_video_platforms(cfg)
        st = ledger.load_state()
        queued = sum(1 for v in st.get("videos", []) if isinstance(v, dict) and v.get("status") in ("queued", "partial_failed"))
        return f"Mode: {env_label} | CDP :9444: {cdp_state} | Platforms: {len(plats)} | Queued: {queued}"
    except Exception:
        return "Mode: Ready | Type 'help' or a number [1-8] to run"


def run_interactive_shell() -> int:
    """Persistent traditional CLI shell (`omnipost> `) that stays open across commands."""
    print(BANNER)
    print(f"  {_live_status_line()}")
    print("-" * 76)
    print(TOP_HELP)

    while True:
        try:
            raw = input("omnipost> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting OmniPost CLI.")
            return 0

        if not raw:
            continue
        low = raw.lower()
        if low in ("0", "exit", "quit", "q"):
            print("Goodbye.")
            return 0
        if low in ("9", "help", "?"):
            print(f"\n  {_live_status_line()}\n")
            print(TOP_HELP)
            continue
        if low in ("clear", "cls"):
            os.system("cls" if os.name == "nt" else "clear")
            print(BANNER)
            continue

        tokens = SHORTCUT_MAP.get(low) or shlex.split(raw, posix=(os.name != "nt"))
        if tokens == ["help"]:
            print(TOP_HELP)
            continue
        try:
            _dispatch(tokens)
        except SystemExit:
            pass
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
        print()


def _dispatch(argv: list[str]) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if not args.command:
        ap.print_help()
        return 0

    if args.command == "doctor":
        from scripts import doctor
        d_args: list[str] = []
        if args.live:
            d_args.append("--live")
        if args.json:
            d_args.append("--json")
        return _invoke_with_argv(doctor.main, d_args)

    if args.command == "status":
        from scripts import video_watcher
        return _invoke_with_argv(video_watcher.main, ["status"])

    if args.command == "schedule":
        from scripts import due
        s_args = ["show"] + (["--date", args.date] if args.date else [])
        return _invoke_with_argv(due.main, s_args)

    if args.command == "browser":
        from scripts import browser as cdp_browser
        from scripts import open_browser, profile_backup

        if args.browser_action == "open":
            o_args = ["--ttl", str(args.ttl)]
            if args.notify:
                o_args.append("--notify")
            if args.no_tunnel:
                o_args.append("--no-tunnel")
            return open_browser.main(o_args)
        if args.browser_action == "check":
            return open_browser.main(["--check"])
        if args.browser_action == "backup":
            print(json.dumps(profile_backup.backup_profile(), indent=2))
            return 0
        if args.browser_action == "restore":
            print(json.dumps(profile_backup.restore_profile_backup(), indent=2))
            return 0
        if args.browser_action == "close":
            closed = cdp_browser.graceful_close()
            backup_res = profile_backup.backup_profile() if closed else {"ok": False, "reason": "close_failed"}
            print(json.dumps({"closed": closed, "profile_backup": backup_res}, indent=2))
            return 0 if closed else 1

    if args.command == "portal":
        from scripts import login_portal
        if args.portal_action == "status":
            return login_portal.main(["status"])
        if args.portal_action == "stop":
            return login_portal.main(["stop"])
        p_args = ["start", "--minutes", str(args.minutes)]
        if args.notify:
            p_args.append("--notify")
        if args.no_tunnel:
            p_args.append("--no-tunnel")
        return login_portal.main(p_args)

    if args.command == "scan":
        from scripts import video_watcher
        return _invoke_with_argv(video_watcher.main, ["scan"])

    if args.command == "run":
        from scripts import video_watcher
        r_args = ["run-once"]
        if args.now:
            r_args.append("--now")
        if args.dry_run:
            r_args.append("--dry-run")
        return _invoke_with_argv(video_watcher.main, r_args)

    if args.command == "watch":
        from scripts import video_watcher
        w_args = ["watch"]
        if args.interval:
            w_args.extend(["--interval", str(args.interval)])
        if args.dry_run:
            w_args.append("--dry-run")
        return _invoke_with_argv(video_watcher.main, w_args)

    return 0


def main(argv: list[str] | None = None) -> int:
    effective = list(sys.argv[1:] if argv is None else argv)
    if not effective:
        return run_interactive_shell()
    return _dispatch(effective)


def _invoke_with_argv(fn, args: list[str]) -> int:
    old = sys.argv
    try:
        sys.argv = [sys.argv[0], *args]
        return int(fn() or 0)
    finally:
        sys.argv = old


if __name__ == "__main__":
    sys.exit(main())
