# Deployment, Credentials, and Client Setup Guide

Detailed setup reference for deploying `omnipost-video` on a 2 vCPU / 4 GB RAM Linux VPS and configuring external accounts.

## 1. Recommended Platform Account Types

| Platform | Recommended Account Type | Notes |
| :--- | :--- | :--- |
| Instagram | Professional (Creator) | Unlocks Reels insights while keeping the full Reels audio library available. |
| Facebook | Facebook Page | Set `platforms.facebook.page_name` in `config.json` and switch the active profile to that Page once inside Chrome. Leave `page_name` empty to fall back to the personal profile. |
| YouTube Studio | Niche Brand Channel | Set `made_for_kids: false`. Use `visibility: "unlisted"` during testing and `"public"` in production. |
| Meta Threads | Creator Account | Link with the same niche Instagram Creator account. |
| X (Twitter) | Creator Account | Works on the free tier for `.mp4` uploads and 275-character captions. |
| Dailymotion | Dedicated Channel | Uses the official free Data API (`published: true`, `is_created_for_kids: false`). |

## 2. Credentials Setup (`.env` and `config.json`)

### Dailymotion Free API
1. Open Dailymotion Studio -> Settings / API Keys and create an API Key and Secret.
2. Add these variables to `.env`:
   - `DAILYMOTION_API_KEY`
   - `DAILYMOTION_API_SECRET`
   - `DAILYMOTION_USERNAME`
   - `DAILYMOTION_PASSWORD`

### Telegram Alerts
1. Message `@BotFather` on Telegram, run `/newbot`, and copy the token into `TELEGRAM_BOT_TOKEN` in `.env`.
2. Open your new bot in Telegram and send `/start`.
3. Fetch your numeric `chat_id` (via `@userinfobot` or `https://api.telegram.org/bot<TOKEN>/getUpdates`) and set `TELEGRAM_CHAT_ID` in `.env`.
4. Verify with:
   ```bash
   python scripts/login_setup.py --check --test-telegram
   ```

### Google Drive Watcher (Read-Only Service Account)
1. In Google Cloud Console, enable the **Google Drive API** and create a **Service Account**.
2. Download the JSON key to `credentials/gdrive-service-account.json`.
3. Share your target Google Drive folder (Viewer access) with the service account's `client_email`.
4. In `config.json`, set `watcher.google_drive.enabled` to `true` and set `watcher.google_drive.folder_id`.
5. Downloaded videos are tracked by `drive_file_id` in `state.json` so files are never re-queued and your Drive folder remains untouched.

### Sidecar Metadata Format
If you do not want LLM-generated titles and hashtags, place a sidecar file next to `clip01.mp4`:
- `clip01.txt`: First line is used as the title; remaining lines become the caption and inline `#hashtags`.
- `clip01.json`:
  ```json
  {
    "title": "Short Hook Title",
    "caption": "One or two sentence summary.",
    "hashtags": ["#affiliatemarketing", "#tools"]
  }
  ```

## 3. Linux VPS Deployment

### Docker Compose (Recommended)
```bash
cp config.example.json config.json
cp .env.example .env
touch state.json
mkdir -p incoming_videos archived_videos credentials shots
docker compose up -d --build
```

### Bare-Metal Ubuntu/Debian (`systemd`)
```bash
sudo bash scripts/deploy_vps.sh
```
This installs Chromium, `Xvfb`, `fluxbox`, `x11vnc`, `novnc`, `websockify`, `xdotool`, and `cloudflared`, creates `.venv`, and enables `systemd/omnipost-video.service`.

## 4. On-Demand One-Time Browser Login (`noVNC` + `cloudflared`)

`noVNC` is disabled by default (`ENABLE_NOVNC=0`, bound only to `127.0.0.1:6080`) so no VNC port stays exposed 24/7.

To open a temporary login session for a client:
```bash
python scripts/login_portal.py start
```
This command:
1. Opens all enabled CDP login tabs inside Chrome (`x.com`, `threads.net`, `instagram.com`, `studio.youtube.com`, `facebook.com`).
2. Starts password-protected `x11vnc` (`-localhost`) and `websockify` on `127.0.0.1:6080`.
3. Starts an on-demand `cloudflared` Quick Tunnel (`https://<random>.trycloudflare.com/vnc.html`) and prints the one-time `vnc_password`.
4. Spawns a watchdog that shuts the portal down automatically after 30 minutes.

When logins are finished, close the portal immediately and verify:
```bash
python scripts/login_portal.py stop
python scripts/login_setup.py --check --test-telegram
python scripts/doctor.py --live
```
To use an SSH tunnel instead of `cloudflared`, run `python scripts/login_portal.py start --no-tunnel` and forward port `6080` with `ssh -L 6080:127.0.0.1:6080 user@your-vps-ip`.
