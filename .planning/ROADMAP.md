# OmniPost Video Roadmap

## Milestone v1.0 — 6-Platform Affiliate Video Syndication Engine

### Phase 1: Foundation, Dual Watcher, Queue Ledger, X & Threads `.mp4` — **COMPLETE**
- Reusable core modules (`adapters/base.py`, `scripts/browser.py`, `scripts/browser_daemon.py`, `scripts/errors.py`, `scripts/notify.py`, `scripts/notify_webhook.py`, `scripts/publish_worker.py`, `scripts/doctor.py`, `scripts/due.py`)
- Config & env templates (`config.example.json`, `.env.example`, `Dockerfile`, `docker-compose.yml`, `systemd/omnipost-video.service`)
- Dual watcher (`scripts/video_watcher.py`) + crash-safe `state.json` v4.0 (`scripts/ledger.py`) + LLM metadata fallback (`scripts/llm.py`)
- X & Threads `.mp4` upgrades (`adapters/x.py`, `scripts/post.py`, `adapters/threads.py`, `scripts/validator.py`)

### Phase 2: Remaining 4 Platform Adapters — **COMPLETE**
- `adapters/dailymotion.py` (Official Free Data API)
- `adapters/instagram.py` (Chrome CDP Instagram Reels)
- `adapters/youtube_studio.py` (Chrome CDP YouTube Shorts)
- `adapters/facebook.py` (Chrome CDP Page Reels + Personal Profile fallback)
- `adapters/__init__.py` exports + unit tests

### Phase 3: OS/X11 Cursor, Retention, Caption Tuning & Fiverr Handover — **COMPLETE**
- OS/X11 Bezier cursor sync & human pacing in `scripts/browser.py` (`xdotool` / `SetCursorPos`)
- 14-day `archived_videos/` auto-pruning & platform-tailored hashtag budgets
- 1-command 5-tab `noVNC` login bootstrapper (`scripts/login_setup.py`) & on-demand 30-min `cloudflared` HTTPS portal (`scripts/login_portal.py`)
- `Dockerfile` / `scripts/deploy_vps.sh` `xdotool` + `cloudflared` provisioning & `ENABLE_NOVNC=0` default

### Phase 4: Client-Ready Handover & Dry-Run Verification — **COMPLETE**
- Best-practice account type hints (`Instagram Creator`, `Facebook Page` default with Profile fallback) in `config.example.json`
- Complete Client Handover Checklist in `README.md` (account types, Dailymotion API keys, Telegram BotFather + `chat_id`, Google Drive Service Account, 3x/day jitter + max-3-retries + fixed CTA, and `login_portal.py`)
- Local sample 9:16 `.mp4` dry-run verification + `pytest` gate + GitHub & Monday.com sync

### Phase 5: Bug Fixes, Batch Drop Wiring, Live Smoke Test & VPS Go-Live — **COMPLETE (Code)**
- Fix `adapters/facebook.py` Page switcher (`SWITCH_PAGE_JS` opens profile menu before selecting `page_name`)
- Harden `adapters/youtube_studio.py` title/description input with CDP `Input.insertText` fallback
- Add Google Drive duplicate filename collision guard (`file_id[:6]_` prefix) in `scripts/video_watcher.py`
- Detect Docker `state.json`/`.env` directory bind-mount mistakes in `scripts/doctor.py`

### Phase 6: Scheduled Runtime Hardening & Pre-Flight UAT — **COMPLETE (Code)**
- Fix Instagram `CHECK_SESSION_JS` logged-out `/popular/` false-positive (`adapters/instagram.py`)
- Guard `cleanup_completed_video()` against archiving/deleting non-terminal videos (`scripts/video_watcher.py`)
- Add auth fast-fail + progressive retry backoff, cross-process `_watcher_lock()`, Drive `nextPageToken` pagination & `poll_interval_seconds` throttling (`scripts/video_watcher.py`)
- Escape single quotes in Windows PowerShell toast notifications (`scripts/notify.py`)
- Next (User UAT): Sign into visible Chrome `9444`, run `login_setup.py --check`, drop 1 sample `.mp4` for live smoke test, then deploy to Linux VPS

### Phase 7: 1-Command Smart Browser / VPS HTTPS Portal & Crash-Proof Session Persistence — **COMPLETE (Code)**
- 1-command launcher `scripts/open_browser.py` auto-detecting local desktop vs. Linux VPS/Docker (`login_portal.py start` 30m password-protected HTTPS tunnel + optional `--notify` Telegram delivery)
- Browser durability in `scripts/browser.py` (`--password-store=basic` on Linux/Docker, Windows `SW_SHOWNORMAL` GUI launch, `graceful_close()` SQLite cookie flush)
- Profile snapshot backup/restore (`scripts/profile_backup.py`) + 24h passive session keep-alive & re-login Telegram alert in `scripts/video_watcher.py`

### Phase 8: Polished Installable CLI (`omnipost`), Guaranteed-Visible Browser & Verification — **COMPLETE**
- Installable `pyproject.toml` + `scripts/cli.py` (`omnipost --help` with categorized commands & process-launch descriptions)
- Windows `ShellExecuteW` visible Chrome launch + hidden-window recovery in `scripts/browser.py` & `scripts/open_browser.py`
- Live verification via Win32 `MainWindowHandle`, CDP `/json/list`, `chrome-devtools` MCP, and `pytest`

### Phase 9: Open-Source Packaging, Interactive `omnipost>` CLI Shell & Desktop-Visible Browser — **COMPLETE**
- Zero-friction 1-line installers (`install.ps1`, `install.sh`) and portable ZIP-extract wrappers (`omnipost.bat`, `omnipost.sh`)
- Persistent interactive `omnipost>` REPL shell with ASCII banner, live status dashboard, numbered shortcuts, and 1-liner subcommands (`scripts/cli.py`)
- Updated `README.md` with 1-line GitHub install & ZIP quickstart

### Phase 10: Live CDP Audit Fixes, Public Go-Live & Platform Polish — **COMPLETE**
- Switched YouTube Shorts (`public`), Dailymotion (`published: true`), and Facebook (`Creative studio` Page) to Public production defaults
- Fixed Instagram blank-caption hydration race (`Loading...` wait + CDP `Input.insertText` + length check)
- Finalized Dailymotion Studio CDP (`Conversation opener`, `Created for kids: No`, `post_id` `/video/details/<id>` regex)
- Upgraded Gemini hook prompt + added Threads & Facebook post URL readback
