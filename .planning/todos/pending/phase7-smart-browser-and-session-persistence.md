---
created: 2026-11-28T19:50:30+05:30
title: Phase 7 — 1-Command Smart Browser / VPS HTTPS Portal & Crash-Proof Session Persistence
area: browser-and-auth
files:
  - scripts/open_browser.py
  - scripts/browser.py
  - scripts/login_portal.py
  - scripts/profile_backup.py
  - scripts/video_watcher.py
---

## Problem
- Local Windows Chrome can open hidden when spawned with `DETACHED_PROCESS`, and VPS login currently requires chaining multiple commands.
- `login_portal.py` records `expires_at` without an active background auto-stop timer, Linux/Docker Chromium needs `--password-store=basic` + graceful `Browser.close` flushing, and profile backups + daily keep-alive are needed so logins persist long-term even after the temporary HTTPS portal link expires.

## Solution
Implement GSD Phase 7 per `implementation_plan.md` once approved by the user.
