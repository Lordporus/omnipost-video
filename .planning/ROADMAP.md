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
- 1-command 5-tab `noVNC` login bootstrapper (`scripts/login_setup.py`)
- `Dockerfile` / `scripts/deploy_vps.sh` `xdotool` provisioning & `README.md` client handover guide
