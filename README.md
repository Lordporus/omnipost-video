# OmniPost Video

Config-driven 6-platform `.mp4` video syndication bot for affiliate creators, running on Chrome CDP and free APIs with zero monthly SaaS fees.

![OmniPost Video](assets/banner.jpg)

```text
$ python scripts/video_watcher.py run-once --now --dry-run
[WATCHER] Enqueued sample_dryrun_test.mp4 (id=e13cf6429a38bda6, meta=sidecar_txt)
{
  "status": "processed",
  "newly_queued": 1,
  "result": {
    "video_id": "e13cf6429a38bda6",
    "filename": "sample_dryrun_test.mp4",
    "dry_run": true,
    "target_platforms": ["x", "threads", "instagram", "youtube_studio", "facebook"],
    "title": "Top 3 Affiliate AI Tools",
    "full_caption": "Quick breakdown for creators\n\n#affiliatemarketing #aitools #productivity #bonuscontent\n\nfor bonus content check link in bio. drop a comment and follow me"
  }
}
```

## Why This Exists

Social scheduling SaaS tools and paid X/Meta API tiers add recurring monthly costs for simple video syndication. OmniPost Video replaces them with a self-hosted Python watcher that drives a dedicated Chrome CDP profile (for X, Threads, Instagram, YouTube Studio, and Facebook) alongside Dailymotion's free Data API. It enforces crash-safe state in `state.json` so failed uploads retry without double-posting to platforms that already succeeded.

## Quick Start

**Prerequisites:** Python 3.10+, Google Chrome or Chromium, and pre-formatted vertical 9:16 `.mp4` videos (under 60s, no `ffmpeg` re-encoding).

### Option A: 1-Line Install (Windows / Linux VPS / AI Agents)
```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/Lordporus/omnipost-video/main/install.ps1 | iex
```
```bash
# Linux VPS / macOS
curl -fsSL https://raw.githubusercontent.com/Lordporus/omnipost-video/main/install.sh | bash
```
Or install directly via `pip`:
```bash
pip install git+https://github.com/Lordporus/omnipost-video.git
```

### Option B: Download GitHub ZIP & Run Immediately
Extract the ZIP anywhere, open a terminal in the folder, and run:
- **Windows:** `.\omnipost.bat` (interactive `omnipost>` shell) or `.\omnipost.bat --help`
- **Linux / macOS:** `./omnipost.sh` (interactive `omnipost>` shell) or `./omnipost.sh --help`

Running `omnipost` with no arguments opens the persistent **`omnipost>`** interactive CLI shell with live status, categorized commands, and exact background process visibility.

```bash
git clone https://github.com/Lordporus/omnipost-video.git
cd omnipost-video
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

cp config.example.json config.json
cp .env.example .env
python scripts/doctor.py --json
```

Next, open the dedicated Chrome profile (port `9444`) to sign into your accounts once, verify sessions, and test a dry-run:

```bash
python scripts/login_setup.py
python scripts/login_setup.py --check
# Drop a sample .mp4 into incoming_videos/, then preview without posting:
python scripts/video_watcher.py run-once --now --dry-run
```

For Linux VPS deployment (`Docker` / `systemd`), on-demand `noVNC` + `cloudflared` client logins, and Google Drive / Dailymotion / Telegram setup, see [docs/DEPLOYMENT_AND_SETUP.md](docs/DEPLOYMENT_AND_SETUP.md).

## Architecture & Supported Platforms

| Platform | Transport | Target Format | Adapter |
| :--- | :--- | :--- | :--- |
| X (Twitter) | Chrome CDP (`9444`) | Native `.mp4` + 275c caption | `adapters/x.py` |
| Meta Threads | Chrome CDP (`9444`) | Video post + 480c caption | `adapters/threads.py` |
| Instagram | Chrome CDP (`9444`) | Reels + 2,100c caption | `adapters/instagram.py` |
| YouTube Studio | Chrome CDP (`9444`) | Shorts (`made_for_kids: false`) | `adapters/youtube_studio.py` |
| Facebook | Chrome CDP (`9444`) | Page Reels (or Profile fallback) | `adapters/facebook.py` |
| Dailymotion | Official Free REST API | Channel video upload | `adapters/dailymotion.py` |

- **Dual Watcher (`scripts/video_watcher.py`):** Polls `incoming_videos/` and an optional read-only Google Drive folder (`watcher.google_drive`), resolving sidecar `.json`/`.txt` metadata or generating titles and niche hashtags via `scripts/llm.py`, then appending `caption.cta`.
- **Scheduler (`scripts/due.py`):** Publishes 1 queued video per slot across 3 daily slots (`10:00`, `15:00`, `20:00`) with 7-15 minute deterministic jitter.
- **Crash-Safe Ledger (`scripts/ledger.py`):** Stores per-video, per-platform status in `state.json` (Schema v4.0) using OS file locks, `.next` journals, and `.bak` recovery. Retries failed platforms only (max 3 retries), sends a Telegram summary (`scripts/notify.py`), and archives completed videos to `archived_videos/` (auto-pruned after 14 days).
- **OS Cursor Sync (`scripts/browser.py`):** Moves the OS/X11 pointer via `xdotool` (Linux `Xvfb`) or `SetCursorPos` (Windows) along Bezier curves so cursor movement is visible in `noVNC` without injecting elements into Chrome's DOM.

## Common Commands & Config

```bash
python scripts/video_watcher.py scan                      # Scan local + Drive and enqueue new .mp4s
python scripts/video_watcher.py status                    # Show queued, active, and completed videos
python scripts/video_watcher.py run-once --now --dry-run  # Preview next video dispatch without posting
python scripts/video_watcher.py run-once --now            # Publish next queued video immediately
python scripts/video_watcher.py watch                     # Run continuous watcher + 3x/day scheduler
python scripts/login_portal.py start                      # Start 30-min password-protected noVNC + HTTPS tunnel
python scripts/login_portal.py stop                       # Tear down login portal immediately
python scripts/doctor.py --live                           # Check config, Chrome, and live platform sessions
```

Key environment variables in `.env` (see `.env.example` for all options):

- **LLM Fallback:** `LLM_PROVIDER` (`gemini`, `openai`, `anthropic`, `openrouter`, `ollama`), `GEMINI_API_KEY`
- **Dailymotion API:** `DAILYMOTION_API_KEY`, `DAILYMOTION_API_SECRET`, `DAILYMOTION_USERNAME`, `DAILYMOTION_PASSWORD`
- **Google Drive:** `GDRIVE_CREDENTIALS_FILE`, `GDRIVE_FOLDER_ID`
- **Notifications:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`
- **Optional Legacy Mode:** Set `"enable_text_rotation": true` in `config.json` only if adding text-rotation adapters later (disabled by default).

## Honest Limits & Troubleshooting

- **Platform DOM Changes:** Web composers on X, Threads, Instagram, YouTube Studio, and Facebook occasionally rename `aria-label` or button selectors. When a CDP step fails, redacted screenshots and HTML snapshots are saved under `shots/` (up to 20 per platform) so you can inspect and update the selector.
- **Session Expiry:** Cookies in `~/.omnipost-video/chrome-profile` (or `/app/browser-data` in Docker) expire periodically or trigger 2FA. When Telegram sends a session-expired alert, run `python scripts/login_portal.py start` on the VPS (or `python scripts/login_setup.py` locally) to sign back in.
- **Port `9444` vs `9222`:** OmniPost Video defaults to CDP port `9444` so it does not collide with an everyday browser or debugger on `9222`. If port `9444` is blocked or stale locks remain, run `python scripts/browser.py info` and remove any `Singleton*` files in the profile directory.
- **Google Drive Service Account Permissions:** If `sync_google_drive` logs auth or empty-folder errors, confirm `credentials/gdrive-service-account.json` exists and that the Drive folder is shared with the service account's `client_email` (Viewer access).
