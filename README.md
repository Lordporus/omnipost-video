# OmniPost Video (`omnipost-video`)

Config-driven **6-platform vertical `.mp4` video syndication bot** (\$0/month API fees) for affiliate creators.

---

## 1. Architecture & Supported Platforms

- **5 Chrome CDP Platforms (Sequential Execution on Shared Profile, Port `9444`):**
  - **X (Twitter)** (`adapters/x.py`)
  - **Meta Threads** (`adapters/threads.py`)
  - **Instagram Reels** (`adapters/instagram.py`)
  - **YouTube Studio Shorts** (`adapters/youtube_studio.py`)
  - **Facebook Reels** (`adapters/facebook.py` — Page Reels default via `page_name`, Personal Profile fallback when blank)
- **1 Official Free API Platform:**
  - **Dailymotion** (`adapters/dailymotion.py` — OAuth password grant + streaming multipart upload)
- **Dual Input Watcher (`scripts/video_watcher.py`):**
  - Watches `./incoming_videos` and optionally a read-only **Google Drive** folder (Service Account JSON) for pre-formatted **9:16 `.mp4` videos (<60s)**—uploaded as-is without `ffmpeg` re-encoding.
- **Smart Metadata & Fixed CTA:**
  - Uses sidecar `.json` or `.txt` metadata if present, otherwise generates title + caption + niche hashtags via LLM (`scripts/llm.py`) or deterministic fallback.
  - Always appends your configured CTA (default: `"for bonus content check link in bio. drop a comment and follow me"`), adapting hashtag density per platform (`3` on X/Threads, `5` on IG/YT/FB/Dailymotion) while preserving the CTA verbatim even under X's 280-char limit.
- **Crash-Safe Ledger & Retry (`scripts/ledger.py`):**
  - `state.json` (Schema v4.0) with cross-process OS locks, `.next` journal, and `.bak` recovery.
  - Zero double-posts; retries **failed platforms only** up to `3` times before marking `skipped`, sending a **Telegram summary alert**, and archiving/deleting the `.mp4` (`14`-day auto-prune on `archived_videos/`).
- **OS/X11 Visible Cursor (`scripts/browser.py`):**
  - Uses `xdotool` (Linux `Xvfb`) / `SetCursorPos` (Windows) + Bezier mouse curves (`cursor_overlay: true`, `human_pacing: true`) so a cursor is visible in `noVNC` with **zero DOM footprint** inside Chrome.
- **Optional Add-On Toggle:**
  - `"enable_text_rotation": false` in `config.json` keeps legacy text + niche-image rotation disabled until enabled.

---

## 2. Client Handover Checklist (Best Practices)

### Step A: Prepare Recommended Account Types
| Platform | Recommended Account Type | Why |
| :--- | :--- | :--- |
| **Instagram** | **Professional → Creator** | Unlocks Reels insights (reach, plays, bio clicks) while keeping the full Reels audio library unlocked. |
| **Facebook** | **Facebook Page** (`page_name` set in `config.json`) | Isolates affiliate Reels from your personal profile, unlocks Page Insights, and converts `"follow me"` CTAs into public Page followers. |
| **YouTube Studio** | **Dedicated Niche Brand Channel** | Keeps Shorts focused on one niche (`made_for_kids: false`, `visibility: "unlisted"` for testing → `"public"` for production). |
| **Meta Threads** | **Creator Account** (linked to IG Creator) | Shares trust and handle consistency with your Instagram Creator account. |
| **X (Twitter)** | **Creator Account** (Free tier supported) | Native `.mp4` + 275-char captions + CTA work on the free tier. |
| **Dailymotion** | **Dedicated Channel** (Free API) | Clean channel description & affiliate bio link alongside automated video uploads. |

> **Tip for Facebook Page:** When logging in via `noVNC` or Chrome, switch the active Facebook profile to your **Target Page** once so `facebook.com/reels/create/` defaults directly to that Page, and set `"page_name": "Your Page Name"` in `config.json`.

---

### Step B: Configure `.env` & `config.json`
```bash
cp config.example.json config.json
cp .env.example .env
```

1. **Dailymotion Free API Keys (`.env`):**
   - Go to **Dailymotion Studio → Settings / API Keys** and create an API Key + Secret.
   - Fill `DAILYMOTION_API_KEY`, `DAILYMOTION_API_SECRET`, `DAILYMOTION_USERNAME`, and `DAILYMOTION_PASSWORD` in `.env`.
2. **Telegram Alerts (`.env`):**
   - Message `@BotFather` on Telegram → `/newbot` → copy the token to `TELEGRAM_BOT_TOKEN`.
   - Send `/start` to your bot, then get your `chat_id` (e.g., via `@userinfobot` or `https://api.telegram.org/bot<TOKEN>/getUpdates`) and set `TELEGRAM_CHAT_ID`.
3. **LLM Key (Optional, `.env`):**
   - Add `GEMINI_API_KEY` (or OpenAI/Claude/OpenRouter) for auto-generated titles & niche hashtags when sidecar `.txt`/`.json` files are absent.
4. **Google Drive Watcher (Optional, Read-Only Service Account):**
   - In Google Cloud Console, enable the **Google Drive API**, create a **Service Account**, and download its JSON key to `credentials/gdrive-service-account.json`.
   - Share your Google Drive drop folder (**Viewer** access) with the service account's `client_email`.
   - In `config.json`, set `"watcher.google_drive.enabled": true` and `"folder_id": "<YOUR_FOLDER_ID>"`. (Files stay untouched in Drive; `drive_file_id` is tracked in `state.json` so videos never re-queue.)

---

## 3. Deployment (2 vCPU / 4 GB RAM Linux VPS)

### Option A: Docker Compose (Recommended)
```bash
touch state.json
mkdir -p incoming_videos archived_videos credentials shots
docker compose up -d --build
```

### Option B: Bare-Metal Ubuntu/Debian VPS (`systemd`)
```bash
sudo bash scripts/deploy_vps.sh
```

---

## 4. One-Time Browser Login via On-Demand HTTPS Portal (`noVNC` + `cloudflared`)

`noVNC` stays **OFF by default** (`ENABLE_NOVNC=0`, bound only to `127.0.0.1:6080`) so no VNC port is exposed 24/7. When the client needs to log into the 5 browser accounts:

```bash
python scripts/login_portal.py start
```

This opens all 5 CDP login tabs (`x.com`, `threads.net`, `instagram.com`, `studio.youtube.com`, `facebook.com`), starts password-protected `x11vnc` + `noVNC`, creates a temporary **Cloudflare Quick Tunnel** (`https://<random>.trycloudflare.com/vnc.html`), prints the one-time `vnc_password`, and automatically shuts down after **30 minutes**.

Once logged in, close the portal immediately and verify everything:
```bash
python scripts/login_portal.py stop
python scripts/login_setup.py --check --test-telegram
python scripts/doctor.py --live
```

*(Prefer SSH tunneling instead? Run `python scripts/login_portal.py start --no-tunnel`, then `ssh -L 6080:127.0.0.1:6080 user@your-vps-ip`.)*

---

## 5. Automation Rules & Useful Commands

- **Schedule:** 3 slots/day (`["10:00", "15:00", "20:00"]`) with `7–15` minute random jitter and `3h` minimum gap.
- **Retries & Cleanup:** Failed platforms only are retried up to `3` times before marking `skipped`; a Telegram summary card is sent once all platforms finish, and the `.mp4` is moved to `archived_videos/` (auto-pruned after `14` days).
- **Optional Sidecars:** Drop `clip01.txt` (Line 1 = title, rest = caption + `#tags`) or `clip01.json` (`{"title": "...", "caption": "...", "hashtags": [...]}`) beside `clip01.mp4`.

```bash
python scripts/video_watcher.py scan                      # Scan local + Drive and enqueue new .mp4s
python scripts/video_watcher.py status                    # Inspect queue & per-platform status
python scripts/video_watcher.py run-once --now --dry-run  # Preview next video dispatch (zero posts)
python scripts/video_watcher.py run-once --now            # Publish next queued video immediately
python scripts/video_watcher.py watch                     # Continuous watcher + 3x/day scheduler
```
